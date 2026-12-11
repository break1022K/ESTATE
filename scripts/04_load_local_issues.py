"""
[4순위 실행] 제주 읍·면·동별 동네 이슈(개발·도로·도시계획 뉴스) 수집 적재 스크립트
- 적재 테이블: local_issues
- 데이터 출처: Google 뉴스 RSS (무인증 · 무료, 제주 지역 언론 기사 수집)
  * '아라일동', '이도이동' 등 분동 명칭은 뉴스 검색 시 '아라동', '이도동'으로 정규화해 매칭률 향상

실행 방법:
  python scripts/04_load_local_issues.py
"""

from __future__ import annotations

import concurrent.futures
import email.utils
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from _db import load_env, run_sql, sql_literal


def normalize_dong_for_news(emd_name: str) -> str:
    """'아라일동' -> '아라동', '삼양삼동' -> '삼양동', '일도일동' -> '일도동' 등 뉴스 헤드라인 검색어 정규화."""
    m = re.match(r"^(.+?)[일이삼사]동$", emd_name)
    if m and len(m.group(1)) >= 2:
        return m.group(1) + "동"
    return emd_name


def fetch_rss_for_region(bjd_code: str, sigungu: str, emd_name: str, per_region: int = 3) -> list[tuple]:
    search_emd = normalize_dong_for_news(emd_name)
    q = f"제주 {sigungu} {search_emd} (개발 OR 도로 OR 도시계획 OR 착공 OR 부동산)"
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": q, "hl": "ko", "gl": "KR", "ceid": "KR:ko"}
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    out: list[tuple] = []
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            root = ET.fromstring(resp.read())
        for item in root.findall("./channel/item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub_raw = (item.findtext("pubDate") or "").strip()
            if not title:
                continue
            pub_date = None
            if pub_raw:
                try:
                    pub_date = email.utils.parsedate_to_datetime(pub_raw).strftime("%Y-%m-%d")
                except Exception:
                    pub_date = None
            out.append((bjd_code, title[:200], link[:400] if link else None, pub_date))
            if len(out) >= per_region:
                break
    except Exception:
        pass
    return out


def main() -> None:
    env = load_env()
    raw = run_sql(
        "SELECT bjd_code || '|' || COALESCE(sigungu_name,'제주시') || '|' || eup_myeon_dong "
        "FROM bjd_regions "
        "WHERE ri_name IS NULL AND SUBSTRING(bjd_code, 6, 5) <> '00000' "
        "ORDER BY bjd_code;",
        env,
    )

    regions: list[tuple[str, str, str]] = []
    for line in raw.splitlines():
        txt = line.strip().strip("()',\"")
        if "|" not in txt:
            continue
        parts = [p.strip() for p in txt.split("|")]
        if len(parts) == 3 and len(parts[0]) == 10 and parts[0].isdigit():
            regions.append((parts[0], parts[1], parts[2]))

    print(f"1) 제주 {len(regions)}개 읍·면·동별 동네 이슈 뉴스 수집 중 (Google 뉴스 RSS)...")
    all_issues: list[tuple] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(fetch_rss_for_region, code, sgg, emd) for code, sgg, emd in regions]
        for fut in concurrent.futures.as_completed(futures):
            all_issues.extend(fut.result())

    print(f"   -> 총 {len(all_issues)}건 지역 뉴스 수집 완료")
    if not all_issues:
        print("수집된 뉴스가 없습니다.")
        return

    vals = ",\n    ".join(
        f"({sql_literal(bjd)}, {sql_literal(hl)}, {sql_literal(url)}, {sql_literal(dt)}, TRUE)"
        for bjd, hl, url, dt in all_issues
    )
    sql = f"""
BEGIN;
TRUNCATE TABLE local_issues RESTART IDENTITY;
INSERT INTO local_issues (bjd_code, headline, source_url, published_date, is_active)
VALUES
    {vals};
COMMIT;

SELECT COUNT(*) AS total_issues, COUNT(DISTINCT bjd_code) AS covered_emd_cnt FROM local_issues;
"""
    out = run_sql(sql, env)
    print(out)
    print("local_issues 적재 완료!")


if __name__ == "__main__":
    main()
