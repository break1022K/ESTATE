"""
[3순위 실행 & 일일 증분 갱신 겸용] 국토교통부 제주 실거래가 수집 및 월간 통계 집계 스크립트
- 적재 테이블:
  1) real_transactions    : 제주시(50110)·서귀포시(50130) 매매·전월세·분양권 실거래
  2) region_monthly_stats : 1단계 메인 화면 최다 거래 읍·면·동 TOP 5 및 5개년 유형별 시세 추이용 집계

실행 모드:
  1) 초기 5개년(60개월) 전체 백필:
     python scripts/03_load_transactions.py --months 60
  2) 매일 아침 09:00 증분 최신화 (과거 데이터 유지 + 최근 3개월만 교체 후 통계 재집계):
     python scripts/03_load_transactions.py --incremental --months 3
"""

from __future__ import annotations

import argparse
import calendar
import concurrent.futures
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date

from _db import load_env, run_sql, sql_literal

LAWD_CODES = ["50110", "50130"]  # 제주시, 서귀포시
PYEONG_SQM = 3.305785

# (property_type, default_deal_type, endpoint_path)
RTMS_ENDPOINTS: list[tuple[str, str, str]] = [
    ("APT", "SALE", "RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev"),
    ("APT", "RENT", "RTMSDataSvcAptRent/getRTMSDataSvcAptRent"),
    ("APT", "PRESALE", "RTMSDataSvcSilvTrade/getRTMSDataSvcSilvTrade"),
    ("VILLA", "SALE", "RTMSDataSvcRHTrade/getRTMSDataSvcRHTrade"),
    ("VILLA", "RENT", "RTMSDataSvcRHRent/getRTMSDataSvcRHRent"),
    ("HOUSE", "SALE", "RTMSDataSvcSHTrade/getRTMSDataSvcSHTrade"),
    ("HOUSE", "RENT", "RTMSDataSvcSHRent/getRTMSDataSvcSHRent"),
    ("OFFICETEL", "SALE", "RTMSDataSvcOffiTrade/getRTMSDataSvcOffiTrade"),
    ("COMMERCIAL", "SALE", "RTMSDataSvcNrgTrade/getRTMSDataSvcNrgTrade"),
    ("LAND", "SALE", "RTMSDataSvcLandTrade/getRTMSDataSvcLandTrade"),
    ("FACTORY_WAREHOUSE", "SALE", "RTMSDataSvcInduTrade/getRTMSDataSvcInduTrade"),
]


def recent_yyyymm_list(months: int) -> list[str]:
    today = date.today()
    y, m = today.year, today.month
    out = []
    for _ in range(months):
        out.append(f"{y:04d}{m:02d}")
        m -= 1
        if m == 0:
            y -= 1
            m = 12
    out.reverse()
    return out


def build_bjd_lookup(env: dict[str, str]) -> tuple[set[str], dict[tuple[str, str], str]]:
    """bjd_regions에서 (시군구5자리, 읍면동/리 명칭) -> 10자리 bjd_code 매핑 사전 생성."""
    raw = run_sql(
        "SELECT bjd_code || '|' || COALESCE(eup_myeon_dong,'') || '|' || COALESCE(ri_name,'') FROM bjd_regions;",
        env,
    )
    valid_codes: set[str] = set()
    name_map: dict[tuple[str, str], str] = {}
    for line in raw.splitlines():
        txt = line.strip().strip("()',\"")
        if "|" not in txt:
            continue
        parts = [p.strip() for p in txt.split("|")]
        if len(parts) != 3:
            continue
        code, emd, ri = parts
        if len(code) != 10 or not code.isdigit():
            continue
        valid_codes.add(code)
        sgg5 = code[:5]
        if ri:
            name_map[(sgg5, ri)] = code
            if emd:
                name_map[(sgg5, f"{emd} {ri}")] = code
        elif emd:
            name_map[(sgg5, emd)] = code
    return valid_codes, name_map


def parse_int(val: str | None) -> int:
    if not val:
        return 0
    cleaned = val.replace(",", "").strip()
    try:
        return int(float(cleaned))
    except ValueError:
        return 0


def parse_float(val: str | None) -> float | None:
    if not val:
        return None
    cleaned = val.replace(",", "").strip()
    try:
        return round(float(cleaned), 2)
    except ValueError:
        return None


def safe_date(y_str: str, m_str: str, d_str: str) -> str:
    y = parse_int(y_str) or date.today().year
    m = min(12, max(1, parse_int(m_str) or 1))
    max_d = calendar.monthrange(y, m)[1]
    d = min(max_d, max(1, parse_int(d_str) or 1))
    return f"{y:04d}-{m:02d}-{d:02d}"


def probe_active_endpoints(encoded_key: str, test_ymd: str) -> tuple[list[tuple[str, str, str]], dict[str, str]]:
    """본 수집 전 엔드포인트별 권한(403 등) 사전 점검 — 미승인 API에 불필요한 수십 회 호출 방지."""
    active: list[tuple[str, str, str]] = []
    inactive: dict[str, str] = {}
    for pt, dt, ep in RTMS_ENDPOINTS:
        url = f"https://apis.data.go.kr/1613000/{ep}?serviceKey={encoded_key}&LAWD_CD=50110&DEAL_YMD={test_ymd}&numOfRows=1&pageNo=1"
        try:
            with urllib.request.urlopen(url, timeout=12) as resp:
                _ = resp.read()
            active.append((pt, dt, ep))
        except urllib.error.HTTPError as e:
            if e.code == 403:
                inactive[f"{pt}_{dt}"] = "HTTP 403 (포털 미승인/동기화 대기)"
            else:
                active.append((pt, dt, ep))
        except Exception:
            active.append((pt, dt, ep))
    return active, inactive


def fetch_single_month(
    encoded_key: str,
    prop_type: str,
    base_deal_type: str,
    ep_path: str,
    lawd_cd: str,
    deal_ymd: str,
) -> tuple[str, list[dict[str, str]], str | None]:
    items_out: list[dict[str, str]] = []
    page = 1
    while True:
        time.sleep(0.08)  # 공공데이터포털 초당 트래픽 제한(429) 예방 페이싱
        url = (
            f"https://apis.data.go.kr/1613000/{ep_path}"
            f"?serviceKey={encoded_key}&LAWD_CD={lawd_cd}&DEAL_YMD={deal_ymd}&numOfRows=1000&pageNo={page}"
        )
        raw = ""
        for attempt in range(6):
            try:
                with urllib.request.urlopen(url, timeout=20) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                break
            except urllib.error.HTTPError as e:
                if e.code in (429, 502, 503, 504) and attempt < 5:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                return f"{prop_type}_{base_deal_type}:{deal_ymd}", [], f"HTTP {e.code}"
            except Exception as e:
                if attempt < 3:
                    time.sleep(0.8 * (attempt + 1))
                    continue
                return f"{prop_type}_{base_deal_type}:{deal_ymd}", [], str(e)

        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            return f"{prop_type}_{base_deal_type}:{deal_ymd}", [], "XML ParseError"

        rc = (root.findtext(".//resultCode") or "").strip()
        if rc not in ("00", "000"):
            return f"{prop_type}_{base_deal_type}:{deal_ymd}", [], f"API code={rc}"

        batch = root.findall(".//item")
        for it in batch:
            d = {ch.tag: (ch.text or "").strip() for ch in it}
            d["_prop_type"] = prop_type
            d["_base_deal_type"] = base_deal_type
            d["_lawd_cd"] = lawd_cd
            items_out.append(d)

        total_cnt = parse_int(root.findtext(".//totalCount"))
        if not batch or len(items_out) >= total_cnt:
            break
        page += 1

    return f"{prop_type}_{base_deal_type}:{deal_ymd}", items_out, None


def sync_transactions(*, months: int = 60, incremental: bool = False, workers: int = 4) -> dict:
    env = load_env()
    pub_key = env.get("PUBLIC_DATA_API_KEY", "").strip()
    if not pub_key:
        raise RuntimeError(".env 파일에 PUBLIC_DATA_API_KEY가 비어 있습니다.")
    encoded_key = pub_key if "%" in pub_key else urllib.parse.quote(pub_key, safe="")

    valid_codes, name_map = build_bjd_lookup(env)
    ym_list = recent_yyyymm_list(months)
    start_ym, end_ym = ym_list[0], ym_list[-1]
    start_date_sql = f"{start_ym[:4]}-{start_ym[4:6]}-01"

    mode_str = f"증분 최신화(최근 {months}개월 교체)" if incremental else f"전체 백필(최근 {months}개월 초기 적재)"
    print(f"1) [{mode_str}] 대상 기간: {start_ym} ~ {end_ym}")

    active_eps, inactive_eps = probe_active_endpoints(encoded_key, ym_list[-2] if len(ym_list) >= 2 else end_ym)
    if inactive_eps:
        print("   [사전 점검] 미승인 API 제외:", inactive_eps)

    tasks = [
        (pt, dt, ep, lw, ym)
        for pt, dt, ep in active_eps
        for lw in LAWD_CODES
        for ym in ym_list
    ]

    all_items: list[dict[str, str]] = []
    failed_calls: list[str] = []
    done_cnt = 0
    total_tasks = len(tasks)

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(fetch_single_month, encoded_key, pt, dt, ep, lw, ym)
            for pt, dt, ep, lw, ym in tasks
        ]
        for fut in concurrent.futures.as_completed(futures):
            done_cnt += 1
            label, rows, err = fut.result()
            if err:
                failed_calls.append(f"{label}({err})")
            elif rows:
                all_items.extend(rows)
            if done_cnt % 150 == 0 or done_cnt == total_tasks:
                print(f"   진행률: {done_cnt}/{total_tasks} 요청 완료 (누적 {len(all_items):,}건)", flush=True)

    if failed_calls:
        print(f"   [경고] 일부 요청 실패 ({len(failed_calls)}건): {failed_calls[:5]}")

    if not all_items:
        print("수신된 실거래 레코드가 없어 기존 DB 데이터를 유지합니다.")
        return {"ok": False, "fetched": 0}

    tx_tuples: list[tuple] = []
    for it in all_items:
        prop_type = it["_prop_type"]
        base_dt = it["_base_deal_type"]
        sgg5 = (it.get("sggCd") or it["_lawd_cd"])[:5]
        umd_cd5 = (it.get("umdCd") or "").strip()
        umd_nm = (it.get("umdNm") or "").strip()

        if len(umd_cd5) == 5 and (sgg5 + umd_cd5) in valid_codes:
            bjd_code = sgg5 + umd_cd5
        elif umd_nm and (sgg5, umd_nm) in name_map:
            bjd_code = name_map[(sgg5, umd_nm)]
        else:
            last_tok = umd_nm.split()[-1] if umd_nm else ""
            bjd_code = name_map.get((sgg5, last_tok), f"{sgg5}00000")
            if bjd_code not in valid_codes:
                bjd_code = "5011000000" if sgg5 == "50110" else "5013000000"

        if base_dt == "RENT":
            amount = parse_int(it.get("deposit"))
            m_rent = parse_int(it.get("monthlyRent"))
            deal_type = "WOLSE" if m_rent > 0 else "JEONSE"
        else:
            amount = parse_int(it.get("dealAmount"))
            m_rent = 0
            deal_type = base_dt

        if amount <= 0 and m_rent <= 0:
            continue

        area = (
            parse_float(it.get("excluUseAr"))
            or parse_float(it.get("dealArea"))
            or parse_float(it.get("buildingAr"))
            or parse_float(it.get("totalFloorAr"))
            or parse_float(it.get("plottageAr"))
        )
        pyeong_price = None
        if area and area > 0 and amount > 0 and deal_type in ("SALE", "PRESALE", "JEONSE"):
            pyeong_price = round(amount / (area / PYEONG_SQM))

        flr_str = (it.get("floor") or "").strip()
        floor_val = int(flr_str) if flr_str.lstrip("-").isdigit() else None

        c_date = safe_date(it.get("dealYear", ""), it.get("dealMonth", ""), it.get("dealDay", ""))
        if c_date < start_date_sql:
            continue
        is_canceled = bool((it.get("cdealType") or "").strip())
        jibun_raw = (it.get("jibun") or "").strip() or None

        tx_tuples.append(
            (bjd_code, jibun_raw, prop_type, deal_type, c_date, amount, m_rent, area, floor_val, pyeong_price, is_canceled)
        )

    print(f"2) PostgreSQL real_transactions 반영 중 ({len(tx_tuples):,}건)...")
    sql_chunks = ["BEGIN;"]
    if incremental:
        sql_chunks.append(f"DELETE FROM real_transactions WHERE contract_date >= {sql_literal(start_date_sql)};")
    else:
        sql_chunks.append("TRUNCATE TABLE real_transactions RESTART IDENTITY;")

    batch_size = 2500
    for i in range(0, len(tx_tuples), batch_size):
        chunk = tx_tuples[i : i + batch_size]
        vals = ",\n    ".join(
            f"(NULL, NULL, {sql_literal(bjd)}, {sql_literal(jb)}, {sql_literal(pt)}, {sql_literal(dt)}, "
            f"{sql_literal(cd)}, {amt}, {mr}, {sql_literal(ar)}, {sql_literal(fl)}, {sql_literal(pp)}, {sql_literal(canc)})"
            for bjd, jb, pt, dt, cd, amt, mr, ar, fl, pp, canc in chunk
        )
        sql_chunks.append(
            f"""
INSERT INTO real_transactions
    (pnu, mgm_bldrgst_pk, bjd_code, jibun_raw, property_type, deal_type, contract_date,
     deal_amount_manwon, monthly_rent_manwon, exclusive_or_land_area, deal_floor, pyeong_price_manwon, is_canceled)
VALUES
    {vals};
"""
        )

    # 이미 캐싱된 parcels가 있으면 비마스킹 지번으로 PNU 자동 매칭 복원
    sql_chunks.append(
        """
-- 비마스킹 실거래 지번 -> 19자리 PNU 일괄 매칭 (+ 신축 분할 등으로 parcels에 없는 필지 기본 행 보충)
WITH parsed_tx AS (
    SELECT
        tx_id,
        bjd_code,
        (TRIM(jibun_raw) LIKE '산%' OR TRIM(jibun_raw) LIKE '임%') AS is_mtn,
        LPAD(SPLIT_PART(REGEXP_REPLACE(TRIM(jibun_raw), '^[산임 ]+', ''), '-', 1), 4, '0') AS bun,
        LPAD(COALESCE(NULLIF(SPLIT_PART(REGEXP_REPLACE(TRIM(jibun_raw), '^[산임 ]+', ''), '-', 2), ''), '0'), 4, '0') AS ji,
        TRIM(jibun_raw) AS jibun_raw
    FROM real_transactions
    WHERE pnu IS NULL
      AND jibun_raw IS NOT NULL
      AND jibun_raw NOT LIKE '%*%'
      AND REGEXP_REPLACE(TRIM(jibun_raw), '^[산임 ]+', '') ~ '^[0-9]{1,4}(-[0-9]{1,4})?$'
),
with_pnu AS (
    SELECT
        tx_id, bjd_code, is_mtn, bun, ji, jibun_raw,
        bjd_code || (CASE WHEN is_mtn THEN '2' ELSE '1' END) || bun || ji AS calc_pnu
    FROM parsed_tx
),
missing_parcels AS (
    INSERT INTO parcels (pnu, bjd_code, is_mountain, bun, ji, jibun_text, synced_at, updated_at)
    SELECT DISTINCT ON (w.calc_pnu)
        w.calc_pnu, w.bjd_code, w.is_mtn, w.bun, w.ji,
        LEFT(TRIM(COALESCE(b.sigungu_name, '') || ' ' || b.eup_myeon_dong || COALESCE(' ' || b.ri_name, '') || ' ' || w.jibun_raw), 40),
        NOW(), NOW()
    FROM with_pnu w
    JOIN bjd_regions b ON b.bjd_code = w.bjd_code
    LEFT JOIN parcels p ON p.pnu = w.calc_pnu
    WHERE p.pnu IS NULL
    ORDER BY w.calc_pnu
    ON CONFLICT (pnu) DO NOTHING
    RETURNING pnu
)
UPDATE real_transactions t
SET pnu = w.calc_pnu
FROM with_pnu w
WHERE t.tx_id = w.tx_id;

-- building_ledgers가 이미 적재되어 있으면 대표 건축물대장 PK도 자동 연결
UPDATE real_transactions t
SET mgm_bldrgst_pk = rep.mgm_bldrgst_pk
FROM (
    SELECT DISTINCT ON (pnu) pnu, mgm_bldrgst_pk
    FROM building_ledgers
    ORDER BY pnu, (ledger_type = 'RECAP') DESC, tot_area_sqm DESC NULLS LAST
) rep
WHERE t.pnu = rep.pnu
  AND t.property_type <> 'LAND'
  AND t.mgm_bldrgst_pk IS NULL;

TRUNCATE TABLE region_monthly_stats RESTART IDENTITY;

-- (A) 읍·면·동별 + 유형별 월간 매매 통계
INSERT INTO region_monthly_stats (stat_yyyymm, bjd_code, property_type, deal_count, avg_deal_manwon, updated_at)
SELECT
    TO_CHAR(t.contract_date, 'YYYYMM') AS stat_yyyymm,
    CASE
        WHEN EXISTS (SELECT 1 FROM bjd_regions b WHERE b.bjd_code = SUBSTRING(t.bjd_code, 1, 8) || '00')
        THEN SUBSTRING(t.bjd_code, 1, 8) || '00'
        ELSE t.bjd_code
    END AS emd_bjd_code,
    t.property_type,
    COUNT(*) AS deal_count,
    ROUND(AVG(CASE WHEN t.property_type = 'LAND' THEN t.pyeong_price_manwon ELSE t.deal_amount_manwon END))::BIGINT AS avg_deal_manwon,
    NOW()
FROM real_transactions t
WHERE t.is_canceled = FALSE
  AND t.deal_type = 'SALE'
GROUP BY 1, 2, 3;

-- (B) 읍·면·동별 전체 유형 합계 ('ALL' — 1단계 최다 거래 지역 TOP 5용)
INSERT INTO region_monthly_stats (stat_yyyymm, bjd_code, property_type, deal_count, avg_deal_manwon, updated_at)
SELECT
    TO_CHAR(t.contract_date, 'YYYYMM') AS stat_yyyymm,
    CASE
        WHEN EXISTS (SELECT 1 FROM bjd_regions b WHERE b.bjd_code = SUBSTRING(t.bjd_code, 1, 8) || '00')
        THEN SUBSTRING(t.bjd_code, 1, 8) || '00'
        ELSE t.bjd_code
    END AS emd_bjd_code,
    'ALL' AS property_type,
    COUNT(*) AS deal_count,
    ROUND(AVG(t.deal_amount_manwon))::BIGINT AS avg_deal_manwon,
    NOW()
FROM real_transactions t
WHERE t.is_canceled = FALSE
  AND t.deal_type = 'SALE'
  AND SUBSTRING(t.bjd_code, 6, 5) <> '00000'
GROUP BY 1, 2;

-- (C) 제주 전체('5000000000') 유형별 월간 시세·거래량 추이 (1단계 5개년 유형별 시세추이 모달용)
INSERT INTO region_monthly_stats (stat_yyyymm, bjd_code, property_type, deal_count, avg_deal_manwon, updated_at)
SELECT
    TO_CHAR(t.contract_date, 'YYYYMM') AS stat_yyyymm,
    '5000000000' AS bjd_code,
    t.property_type,
    COUNT(*) AS deal_count,
    ROUND(AVG(CASE WHEN t.property_type = 'LAND' THEN t.pyeong_price_manwon ELSE t.deal_amount_manwon END))::BIGINT AS avg_deal_manwon,
    NOW()
FROM real_transactions t
WHERE t.is_canceled = FALSE
  AND t.deal_type = 'SALE'
GROUP BY 1, 3
ON CONFLICT (stat_yyyymm, bjd_code, property_type) DO UPDATE SET
    deal_count = EXCLUDED.deal_count,
    avg_deal_manwon = EXCLUDED.avg_deal_manwon,
    updated_at = NOW();

COMMIT;

SELECT EXTRACT(YEAR FROM contract_date)::INT AS deal_year, COUNT(*) AS tx_cnt
FROM real_transactions
GROUP BY 1
ORDER BY 1;

SELECT COUNT(*) AS total_tx FROM real_transactions;
SELECT COUNT(*) AS total_monthly_stats FROM region_monthly_stats;
"""
    )

    out = run_sql("\n".join(sql_chunks), env)
    print(out)
    print("real_transactions 및 region_monthly_stats 동기화 완료!")
    return {"ok": True, "fetched": len(tx_tuples), "failed_calls": len(failed_calls)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--months", type=int, default=60, help="수집할 최근 개월 수 (초기 기본: 60개월=5년)")
    parser.add_argument("--incremental", action="store_true", help="과거 데이터는 유지하고 대상 기간만 교체(일일 최신화용)")
    parser.add_argument("--workers", type=int, default=4, help="병렬 요청 스레드 수 (기본: 4)")
    args = parser.parse_args()

    if args.incremental and "--months" not in " ".join(os.sys.argv[1:]):
        months = 3
    else:
        months = args.months

    sync_transactions(months=months, incremental=args.incremental, workers=args.workers)


if __name__ == "__main__":
    import os
    main()
