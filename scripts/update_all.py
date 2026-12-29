import json
import math
import os
import re
import statistics
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
START_KST = datetime(2026, 1, 1, 0, 0, 0, tzinfo=KST)
END_KST = datetime(2027, 12, 31, 23, 59, 59, tzinfo=KST)

API_BASE = "https://www.googleapis.com/youtube/v3"
API_KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()
if not API_KEY:
    print("ERROR: YOUTUBE_API_KEY is not set.", file=sys.stderr)
    sys.exit(1)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
TIERS = ["1억+", "1,000만~1억 미만", "300만~1,000만 미만", "200만~300만 미만", "90만~200만 미만"]


def api_get(endpoint, params):
    params = dict(params)
    params["key"] = API_KEY
    url = f"{API_BASE}/{endpoint}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"_error": e.code}


def parse_iso_duration(dur):
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", dur or "")
    if not m:
        return 0
    return int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0)


def percentile(vals, p):
    if not vals:
        return 0
    s = sorted(vals)
    k = (len(s) - 1) * p
    f, c = math.floor(k), math.ceil(k)
    if f == c:
        return round(s[int(k)])
    return round(s[f] * (c - k) + s[c] * (k - f))


def assign_bucket(subs):
    if subs >= 100_000_000:
        return "1억+"
    if subs >= 10_000_000:
        return "1,000만~1억 미만"
    if subs >= 3_000_000:
        return "300만~1,000만 미만"
    if subs >= 2_000_000:
        return "200만~300만 미만"
    return "90만~200만 미만"


def fetch_playlist_2026_2027(playlist_id):
    vids = []
    token = None
    pages = 0
    while pages < 80:
        params = {"part": "contentDetails,snippet", "playlistId": playlist_id, "maxResults": 50}
        if token:
            params["pageToken"] = token
        data = api_get("playlistItems", params)
        if "_error" in data:
            return None, data["_error"]
        items = data.get("items") or []
        if not items:
            break
        hit_old = False
        for it in items:
            pub = it.get("contentDetails", {}).get("videoPublishedAt") or it.get("snippet", {}).get("publishedAt")
            vid = it.get("contentDetails", {}).get("videoId")
            if not pub or not vid:
                continue
            dt = datetime.fromisoformat(pub.replace("Z", "+00:00")).astimezone(KST)
            if dt < START_KST:
                hit_old = True
            elif START_KST <= dt <= END_KST:
                vids.append((vid, dt))
        if hit_old:
            break
        token = data.get("nextPageToken")
        if not token:
            break
        pages += 1
    return vids, None


def fetch_video_details(vid_dt_list):
    seen = set()
    unique = []
    for vid, dt in vid_dt_list:
        if vid not in seen:
            seen.add(vid)
            unique.append((vid, dt))
    results = []
    for i in range(0, len(unique), 50):
        batch = unique[i:i + 50]
        dt_map = {v: dt for v, dt in batch}
        data = api_get("videos", {"part": "statistics,contentDetails,snippet", "id": ",".join(v for v, _ in batch)})
        for it in data.get("items") or []:
            vid = it["id"]
            dur = parse_iso_duration(it.get("contentDetails", {}).get("duration", ""))
            views = int(it.get("statistics", {}).get("viewCount", 0) or 0)
            pub = it.get("snippet", {}).get("publishedAt")
            dt = datetime.fromisoformat(pub.replace("Z", "+00:00")).astimezone(KST) if pub else dt_map[vid]
            if START_KST <= dt <= END_KST:
                results.append({
                    "year": dt.year,
                    "month": dt.month,
                    "week_in_month": min(5, (dt.day - 1) // 7 + 1),
                    "duration_sec": dur,
                    "views": views,
                })
    return results


def build_year_payload(year, generated_at, raw_channels):
    payload = {
        "generated_at_kst": generated_at,
        "year": year,
        "week_rule": "1주차: 1~7일, 2주차: 8~14일, 3주차: 15~21일, 4주차: 22~28일, 5주차: 29~31일 (KST 기준)",
        "channels": [],
    }
    all_dur_views = {"15초 미만": [], "15~30초": [], "31~60초": [], "61~180초 (1~3분)": []}

    for rc in raw_channels:
        videos = [v for v in rc["videos"] if v["year"] == year]
        by_m = defaultdict(list)
        by_mw = defaultdict(list)
        all_v, h1_all = [], []
        for v in videos:
            by_m[v["month"]].append(v["views"])
            by_mw[(v["month"], v["week_in_month"])].append(v["views"])
            all_v.append(v["views"])
            if v["month"] <= 6:
                h1_all.append(v["views"])
            sec = v["duration_sec"]
            if 1 <= sec <= 14:
                all_dur_views["15초 미만"].append(v["views"])
            elif 15 <= sec <= 30:
                all_dur_views["15~30초"].append(v["views"])
            elif 31 <= sec <= 60:
                all_dur_views["31~60초"].append(v["views"])
            elif 61 <= sec <= 180:
                all_dur_views["61~180초 (1~3분)"].append(v["views"])

        h1_med = round(statistics.median(h1_all)) if h1_all else 0
        monthly = {}
        h1_meds, h2_meds = [], []
        for m in range(1, 13):
            vs = by_m.get(m, [])
            med = round(statistics.median(vs)) if vs else 0
            avg = round(sum(vs) / len(vs)) if vs else 0
            p25 = percentile(vs, 0.25)
            p75 = percentile(vs, 0.75)
            brk = round((sum(1 for x in vs if h1_med > 0 and x >= h1_med * 2) / len(vs)) * 100, 1) if vs and h1_med > 0 else 0
            if vs:
                if m <= 6:
                    h1_meds.append(med)
                elif m <= 11:
                    h2_meds.append(med)
            weeks = {}
            for w in range(1, 6):
                wvs = by_mw.get((m, w), [])
                weeks[str(w)] = {
                    "count": len(wvs), "views": sum(wvs),
                    "avg": round(sum(wvs) / len(wvs)) if wvs else 0,
                    "median": round(statistics.median(wvs)) if wvs else 0,
                    "p25": percentile(wvs, 0.25),
                }
            monthly[str(m)] = {
                "count": len(vs), "views": sum(vs), "avg": avg, "median": med,
                "p25": p25, "p75": p75, "breakout_rate": brk, "weeks": weeks,
            }

        h1_to_h2 = None
        if h1_meds and h2_meds:
            a1, a2 = sum(h1_meds) / len(h1_meds), sum(h2_meds) / len(h2_meds)
            h1_to_h2 = round(((a2 - a1) / a1) * 100, 1) if a1 else None

        payload["channels"].append({
            "label": rc["label"], "group": rc["bucket"], "tier": rc["bucket"],
            "channel_id": rc["channel_id"], "channel_title": rc["channel_title"],
            "subscribers": rc["subscribers"], "thumbnail": rc["thumbnail"],
            "source_mode": rc["source_mode"],
            "total_shorts_2026": len(videos), "total_views_2026": sum(all_v),
            "h1_median": h1_med,
            "median_views_2026": round(statistics.median(all_v)) if all_v else 0,
            "p25_views_2026": percentile(all_v, 0.25),
            "h1_to_h2_pct": h1_to_h2,
            "monthly": monthly,
        })

    # Diagnostics
    tier_index, tier_breakout, tier_members = {}, {}, {}
    for t in TIERS:
        elig = [c for c in payload["channels"] if c["tier"] == t and c["h1_median"] > 0 and c["total_shorts_2026"] >= 20]
        tier_members[t] = [c["label"] for c in elig]
        idx_s, brk_s = [], []
        for m in range(1, 13):
            mi, mb = [], []
            for c in elig:
                md = c["monthly"][str(m)]
                if md["count"] > 0:
                    mi.append((md["median"] / c["h1_median"]) * 100.0)
                    mb.append(md["breakout_rate"])
            idx_s.append(round(statistics.median(mi), 1) if mi else None)
            brk_s.append(round(sum(mb) / len(mb), 1) if mb else None)
        tier_index[t] = idx_s
        tier_breakout[t] = brk_s

    strategy_rows = []
    for c in payload["channels"]:
        h1_cnt = sum(c["monthly"][str(m)]["count"] for m in range(1, 7))
        h2_cnt = sum(c["monthly"][str(m)]["count"] for m in range(7, 12))
        h1_views = sum(c["monthly"][str(m)]["views"] for m in range(1, 7))
        h2_views = sum(c["monthly"][str(m)]["views"] for m in range(7, 12))
        h1_m_cnt, h2_m_cnt = h1_cnt / 6.0, h2_cnt / 5.0
        h1_m_views, h2_m_views = h1_views / 6.0, h2_views / 5.0
        h1_meds = [c["monthly"][str(m)]["median"] for m in range(1, 7) if c["monthly"][str(m)]["count"] > 0]
        h2_meds = [c["monthly"][str(m)]["median"] for m in range(7, 12) if c["monthly"][str(m)]["count"] > 0]
        h1_med = sum(h1_meds) / len(h1_meds) if h1_meds else 0
        h2_med = sum(h2_meds) / len(h2_meds) if h2_meds else 0
        if h1_cnt >= 6 and h2_cnt >= 5 and h1_med > 0:
            cnt_chg = round(((h2_m_cnt - h1_m_cnt) / h1_m_cnt) * 100, 1)
            med_chg = round(((h2_med - h1_med) / h1_med) * 100, 1)
            tot_chg = round(((h2_m_views - h1_m_views) / h1_m_views) * 100, 1) if h1_m_views else 0.0
            if cnt_chg >= 20:
                strat = "물량 확대"
                verdict = "총량 방어·성장 성공" if tot_chg >= 10 else ("총량 보합(편당 하락)" if tot_chg >= -15 else "물량 역효과·한계")
            elif cnt_chg <= -20:
                strat = "업로드 감축"
                verdict = "편당 효율 방어·반등" if med_chg >= -5 else ("효율 선방(완만 감소)" if tot_chg >= -25 else "이중 하락(감량+조회급락)")
            else:
                strat = "고정 루틴 유지"
                verdict = "무풍지대·상승" if med_chg >= -5 else ("완만 하락(선방)" if med_chg >= -30 else "루틴 유지 속 급락")
            strategy_rows.append({
                "label": c["label"], "group": c["group"], "tier": c["tier"], "subscribers": c["subscribers"],
                "h1_m_cnt": round(h1_m_cnt, 1), "h2_m_cnt": round(h2_m_cnt, 1), "cnt_chg": cnt_chg,
                "h1_med": round(h1_med), "h2_med": round(h2_med), "med_chg": med_chg, "tot_chg": tot_chg,
                "strategy": strat, "verdict": verdict,
            })

    duration_stats = []
    for bname in ["15초 미만", "15~30초", "31~60초", "61~180초 (1~3분)"]:
        vs = all_dur_views[bname]
        duration_stats.append({
            "bucket": bname, "count": len(vs),
            "median": round(statistics.median(vs)) if vs else 0,
            "avg": round(sum(vs) / len(vs)) if vs else 0,
        })

    dec_up, dec_down = [], []
    for c in payload["channels"]:
        m11, m12 = c["monthly"]["11"], c["monthly"]["12"]
        if m11["count"] > 0 and m12["count"] > 0 and m11["median"] > 0:
            pct = round(((m12["median"] - m11["median"]) / m11["median"]) * 100, 1)
            row = {
                "label": c["label"], "group": c["group"], "channel_id": c["channel_id"],
                "subscribers": c["subscribers"], "m11_cnt": m11["count"], "m12_cnt": m12["count"],
                "m11_med": m11["median"], "m12_med": m12["median"], "pct": pct,
            }
            (dec_up if m12["median"] > m11["median"] else dec_down).append(row)
    dec_up.sort(key=lambda x: x["pct"], reverse=True)
    dec_down.sort(key=lambda x: x["pct"])

    best_tier = max(((t, tier_index[t][10]) for t in TIERS if tier_index[t][10] is not None), key=lambda x: x[1], default=("200만~300만 미만", 0))
    worst_tier = min(((t, tier_index[t][10]) for t in TIERS if tier_index[t][10] is not None), key=lambda x: x[1], default=("1억+", 0))
    best_dur = max(duration_stats, key=lambda x: x["median"]) if duration_stats else {"bucket": "-", "median": 0}
    stopped_chs = [c["label"] for c in payload["channels"] if sum(c["monthly"][str(m)]["count"] for m in range(1, 9)) >= 20 and sum(c["monthly"][str(m)]["count"] for m in range(10, 13)) == 0]
    surged_chs = sorted([r for r in strategy_rows if r["cnt_chg"] >= 100], key=lambda x: x["cnt_chg"], reverse=True)[:4]
    auto_briefing = [
        {
            "tag": "체급 격차 감지", "tone": "danger",
            "title": f"11월 기준 {worst_tier[0]}({worst_tier[1]}점) vs {best_tier[0]}({best_tier[1]}점)",
            "body": f"상반기(1~6월)=100점 대비 {best_tier[0]} 구간이 {worst_tier[0]} 구간보다 약 {round(best_tier[1]/max(1,worst_tier[1]), 1)}배 높은 방어력을 유지 중입니다.",
        },
        {
            "tag": "12월 반등 시그널", "tone": "success",
            "title": f"{len(dec_up)+len(dec_down)}개 중 {len(dec_up)}개 채널 12월 반등 ({round(len(dec_up)/max(1,len(dec_up)+len(dec_down))*100, 1)}%)",
            "body": "상위 반등: " + ", ".join(f"{r['label']}(+{r['pct']}%)" for r in dec_up[:4]) + " · 추가 하락: " + ", ".join(f"{r['label']}({r['pct']}%)" for r in dec_down[:3]),
        },
        {
            "tag": "쇼츠 길이 효율", "tone": "primary",
            "title": f"최고 중앙값 구간: {best_dur['bucket']} ({round(best_dur['median']/10000, 1)}만 뷰)",
            "body": "길이별 편당 중앙값: " + " · ".join(f"{d['bucket']} {round(d['median']/10000, 1)}만({d['count']:,}편)" for d in duration_stats),
        },
        {
            "tag": "업로드 급변 감지", "tone": "warn",
            "title": f"하반기 2배+ 증량 {len(surged_chs)}곳 · 10~12월 중단 {len(stopped_chs)}곳",
            "body": ("물량 급증: " + ", ".join(f"{r['label']}(+{r['cnt_chg']}%)" for r in surged_chs)) + (f" · 업로드 중단: {', '.join(stopped_chs)}" if stopped_chs else ""),
        },
    ]

    payload["diagnostics"] = {
        "tiers": TIERS,
        "tier_members": tier_members,
        "tier_median_index": tier_index,
        "tier_breakout_rate": tier_breakout,
        "strategy_rows": strategy_rows,
        "duration_stats": duration_stats,
        "auto_briefing": auto_briefing,
        "dec_rebound": {
            "comparable": len(dec_up) + len(dec_down),
            "up_count": len(dec_up),
            "down_count": len(dec_down),
            "up_channels": dec_up,
        },
    }
    return payload


def main():
    with open(os.path.join(SCRIPT_DIR, "channels_51.json"), "r", encoding="utf-8") as f:
        ch_list = json.load(f)

    meta_map = {}
    for i in range(0, len(ch_list), 50):
        batch = ch_list[i:i + 50]
        cdata = api_get("channels", {"part": "id,snippet,statistics,contentDetails", "id": ",".join(x["channel_id"] for x in batch)})
        for it in cdata.get("items") or []:
            meta_map[it["id"]] = it

    raw_channels = []
    for entry in ch_list:
        cid = entry["channel_id"]
        ch = meta_map.get(cid)
        if not ch:
            continue
        subs = int(ch.get("statistics", {}).get("subscriberCount", 0) or 0)
        uush_id = "UUSH" + cid[2:]
        uploads_id = ch.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads") or ("UU" + cid[2:])
        mode = "UUSH"
        vids, err = fetch_playlist_2026_2027(uush_id)
        if err is not None:
            mode = "UU_filter_180s"
            vids, err2 = fetch_playlist_2026_2027(uploads_id)
            if err2 is not None:
                vids = []
        videos = fetch_video_details(vids)
        if mode == "UU_filter_180s":
            videos = [v for v in videos if 0 < v["duration_sec"] <= 180]
        raw_channels.append({
            "label": entry["label"],
            "channel_id": cid,
            "channel_title": ch["snippet"]["title"],
            "subscribers": subs,
            "bucket": assign_bucket(subs),
            "thumbnail": ch["snippet"].get("thumbnails", {}).get("default", {}).get("url", ""),
            "source_mode": mode,
            "videos": videos,
        })
        print(f"[OK] {entry['label']} ({subs:,}) | 2026-2027 Shorts: {len(videos)}")

    generated_at = datetime.now(KST).isoformat()
    p2026 = build_year_payload(2026, generated_at, raw_channels)
    p2027 = build_year_payload(2027, generated_at, raw_channels)

    # Save & load daily snapshots
    hist_dir = os.path.join(ROOT_DIR, "history")
    os.makedirs(hist_dir, exist_ok=True)
    hist_path = os.path.join(hist_dir, "daily_snapshots.json")
    hist = []
    if os.path.exists(hist_path):
        try:
            with open(hist_path, "r", encoding="utf-8") as hf:
                hist = json.load(hf)
        except Exception:
            hist = []
    today_str = datetime.now(KST).strftime("%Y-%m-%d")
    snap = {
        "date": today_str,
        "generated_at_kst": generated_at,
        "channels": {
            rc["label"]: {
                "subs": rc["subscribers"],
                "shorts": len(rc["videos"]),
                "views": sum(v["views"] for v in rc["videos"]),
            }
            for rc in raw_channels
        },
    }
    hist = [x for x in hist if x.get("date") != today_str]
    hist.append(snap)
    hist = hist[-180:]
    with open(hist_path, "w", encoding="utf-8") as hf:
        json.dump(hist, hf, ensure_ascii=False, indent=2)

    final_data = dict(p2026)
    final_data["years"] = {"2026": p2026, "2027": p2027}
    final_data["daily_snapshots"] = hist

    index_path = os.path.join(ROOT_DIR, "index.html")
    with open(index_path, "r", encoding="utf-8") as f:
        html = f.read()

    new_json = json.dumps(final_data, ensure_ascii=False)
    updated_html, n = re.subn(r"const DATA = \{.*?\};", lambda _: f"const DATA = {new_json};", html, count=1, flags=re.DOTALL)
    if n != 1:
        print("ERROR: Could not locate const DATA block in index.html", file=sys.stderr)
        sys.exit(1)
    with open(index_path, "w", encoding="utf-8") as f:
        f.write(updated_html)
    print(f"SUCCESS: Updated index.html ({len(updated_html):,} bytes) with 2026+2027 & {len(hist)} daily snapshot(s).")


if __name__ == "__main__":
    main()
