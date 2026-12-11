r"""
[제주 전역 토지·임야 전량 적재] 브이월드 토지특성속성조회(getLandCharacteristics) 법정동 묶음 수집
- 대상: 제주특별자치도 전체 196개 법정동·리 모든 일반 대지('1') 및 산 임야('2') 필지 (약 90~100만 필지)
- 방식:
  1) 법정동(10자리) 단위로 numOfRows=1000 페이징 병렬 수집 (체크포인트 지원으로 중단 시 이어받기 가능)
  2) PostgreSQL \copy 고속 벌크 스테이징 + DISTINCT ON (pnu) UPSERT 적재
  3) 적재 완료 즉시 real_transactions의 비마스킹 실거래(약 7.1만 건)에 19자리 pnu 일괄 매칭

실행 방법:
  python scripts/05a_load_all_parcels.py
"""

from __future__ import annotations

import concurrent.futures
import csv
import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from _db import DEFAULT_WIN_PSQL, ROOT_DIR, load_env, run_sql

ZONE_NAME_TO_CODE: dict[str, str] = {
    "제1종전용주거지역": "UQA111",
    "제2종전용주거지역": "UQA112",
    "제1종일반주거지역": "UQA121",
    "제2종일반주거지역": "UQA122",
    "제3종일반주거지역": "UQA123",
    "준주거지역": "UQA130",
    "중심상업지역": "UQA210",
    "일반상업지역": "UQA220",
    "근린상업지역": "UQA230",
    "유통상업지역": "UQA240",
    "전용공업지역": "UQA310",
    "일반공업지역": "UQA320",
    "준공업지역": "UQA330",
    "보전녹지지역": "UQA410",
    "생산녹지지역": "UQA420",
    "자연녹지지역": "UQA430",
    "보전관리지역": "UQB100",
    "생산관리지역": "UQB200",
    "계획관리지역": "UQB300",
    "농림지역": "UQC001",
    "자연환경보전지역": "UQD001",
}

CHECKPOINT_FILE = ROOT_DIR / "logs" / ".checkpoint_05a_parcels.json"


def _fetch_page(vworld_key: str, bjd_code: str, stdr_year: str, page: int) -> dict:
    params = {
        "key": vworld_key,
        "domain": "localhost",
        "pnu": bjd_code,
        "stdrYear": stdr_year,
        "format": "json",
        "numOfRows": "1000",
        "pageNo": str(page),
    }
    url = "https://api.vworld.kr/ned/data/getLandCharacteristics?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 502, 503, 504) and attempt < 4:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise
        except Exception:
            if attempt < 4:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise
    return {}


def fetch_dong_parcels(vworld_key: str, bjd_code: str, full_region_prefix: str) -> tuple[str, list[tuple], str | None]:
    """단일 10자리 법정동/리의 전체 필지를 최신 stdrMt 기준으로 중복 제거하여 반환."""
    by_pnu: dict[str, tuple[str, tuple]] = {}
    stdr_year = "2025"

    try:
        first = _fetch_page(vworld_key, bjd_code, stdr_year, 1)
        lc = first.get("landCharacteristicss", {})
        total_cnt = int(lc.get("totalCount") or 0)
        if total_cnt == 0:
            # 2025 데이터가 없는 특수 코드일 경우 2024 폴백 확인
            first = _fetch_page(vworld_key, bjd_code, "2024", 1)
            lc = first.get("landCharacteristicss", {})
            total_cnt = int(lc.get("totalCount") or 0)
            stdr_year = "2024"
            if total_cnt == 0:
                return bjd_code, [], None

        total_pages = (total_cnt + 999) // 1000

        def consume(fields: list[dict]) -> None:
            for f in fields:
                pnu = (f.get("pnu") or "").strip()
                if len(pnu) != 19 or not pnu.isdigit():
                    continue
                stdr_mt = (f.get("stdrMt") or "01").strip()
                prev = by_pnu.get(pnu)
                if prev and prev[0] > stdr_mt:
                    continue

                is_mtn = pnu[10] == "2"
                bun = pnu[11:15]
                ji = pnu[15:19]
                mnnm = (f.get("mnnmSlno") or "").strip()
                if not mnnm:
                    b_i, j_i = int(bun), int(ji)
                    mnnm = f"{b_i}-{j_i}" if j_i > 0 else f"{b_i}"
                jibun_tail = f"산 {mnnm}" if (is_mtn and not mnnm.startswith("산")) else mnnm
                jibun_text = f"{full_region_prefix} {jibun_tail}".strip()[:40]

                jimok = (f.get("lndcgrCodeNm") or "").strip() or None
                area = (f.get("lndpclAr") or "").strip() or None
                price_raw = (f.get("pblntfPclnd") or "").strip()
                price = price_raw if (price_raw.isdigit() and int(price_raw) > 0) else None
                road_acc = (f.get("roadSideCodeNm") or "").strip() or None
                t_height = (f.get("tpgrphHgCodeNm") or "").strip() or None
                t_shape = (f.get("tpgrphFrmCodeNm") or "").strip() or None
                z_name = (f.get("prposArea1Nm") or "").strip()
                ord_code = ZONE_NAME_TO_CODE.get(z_name)
                req_farm = "true" if jimok in ("전", "답", "과수원") else "false"

                row = (
                    pnu,
                    bjd_code,
                    ord_code or "",
                    "true" if is_mtn else "false",
                    bun,
                    ji,
                    jibun_text,
                    jimok or "",
                    area or "",
                    price or "",
                    road_acc or "",
                    t_height or "",
                    t_shape or "",
                    t_height or "",
                    req_farm,
                )
                by_pnu[pnu] = (stdr_mt, row)

        consume(lc.get("field", []))
        for page in range(2, total_pages + 1):
            time.sleep(0.04)
            d = _fetch_page(vworld_key, bjd_code, stdr_year, page)
            consume(d.get("landCharacteristicss", {}).get("field", []))

        return bjd_code, [v[1] for v in by_pnu.values()], None
    except Exception as e:
        return bjd_code, [], f"{type(e).__name__}: {e}"


def bulk_copy_parcels(rows: list[tuple], env: dict[str, str]) -> None:
    if not rows:
        return
    u = urllib.parse.urlparse(env["DATABASE_URL"].strip())
    psql_bin = str(DEFAULT_WIN_PSQL)
    proc_env = os.environ.copy()
    proc_env["PGPASSWORD"] = urllib.parse.unquote(u.password or "")
    proc_env["PGCLIENTENCODING"] = "UTF8"

    with tempfile.NamedTemporaryFile("w", suffix=".csv", encoding="utf-8", newline="", delete=False) as cf:
        writer = csv.writer(cf)
        for r in rows:
            writer.writerow(r)
        csv_path = Path(cf.name)

    csv_posix = str(csv_path).replace("\\", "/")
    sql = f"""
BEGIN;
CREATE TEMP TABLE _stg_parcels (
    pnu VARCHAR(19),
    bjd_code VARCHAR(10),
    ordinance_zone_code VARCHAR(30),
    is_mountain BOOLEAN,
    bun VARCHAR(4),
    ji VARCHAR(4),
    jibun_text VARCHAR(40),
    jimok VARCHAR(20),
    area_sqm NUMERIC(14,2),
    official_price_sqm BIGINT,
    road_access VARCHAR(50),
    terrain_height VARCHAR(30),
    terrain_shape VARCHAR(30),
    slope_grade VARCHAR(30),
    requires_farmland_cert BOOLEAN
) ON COMMIT DROP;

\\copy _stg_parcels FROM '{csv_posix}' WITH (FORMAT csv, NULL '');

INSERT INTO parcels (
    pnu, bjd_code, ordinance_zone_code, is_mountain, bun, ji, jibun_text,
    jimok, area_sqm, official_price_sqm, road_access, terrain_height, terrain_shape,
    slope_grade, requires_farmland_cert, synced_at, updated_at
)
SELECT DISTINCT ON (pnu)
    pnu, bjd_code, ordinance_zone_code, is_mountain, bun, ji, jibun_text,
    jimok, area_sqm, official_price_sqm, road_access, terrain_height, terrain_shape,
    slope_grade, requires_farmland_cert, NOW(), NOW()
FROM _stg_parcels
ORDER BY pnu
ON CONFLICT (pnu) DO UPDATE SET
    ordinance_zone_code = COALESCE(EXCLUDED.ordinance_zone_code, parcels.ordinance_zone_code),
    jibun_text = EXCLUDED.jibun_text,
    jimok = COALESCE(EXCLUDED.jimok, parcels.jimok),
    area_sqm = COALESCE(EXCLUDED.area_sqm, parcels.area_sqm),
    official_price_sqm = COALESCE(EXCLUDED.official_price_sqm, parcels.official_price_sqm),
    road_access = COALESCE(EXCLUDED.road_access, parcels.road_access),
    terrain_height = COALESCE(EXCLUDED.terrain_height, parcels.terrain_height),
    terrain_shape = COALESCE(EXCLUDED.terrain_shape, parcels.terrain_shape),
    slope_grade = COALESCE(EXCLUDED.slope_grade, parcels.slope_grade),
    requires_farmland_cert = EXCLUDED.requires_farmland_cert,
    synced_at = NOW(),
    updated_at = NOW();
COMMIT;
"""
    with tempfile.NamedTemporaryFile("w", suffix=".sql", encoding="utf-8", delete=False) as sf:
        sf.write(sql)
        sql_path = Path(sf.name)

    try:
        proc = subprocess.run(
            [
                psql_bin,
                "-h", u.hostname or "localhost",
                "-p", str(u.port or 5432),
                "-U", urllib.parse.unquote(u.username or "estate_user"),
                "-d", (u.path or "/estate").lstrip("/") or "estate",
                "-X", "-v", "ON_ERROR_STOP=1",
                "-f", str(sql_path),
            ],
            env=proc_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            raise RuntimeError(f"벌크 적재 실패: {proc.stderr}")
    finally:
        csv_path.unlink(missing_ok=True)
        sql_path.unlink(missing_ok=True)


def main() -> None:
    env = load_env()
    vworld_key = env["VWORLD_API_KEY"].strip()

    raw = run_sql(
        "SELECT bjd_code || '|' || COALESCE(sigungu_name,'') || '|' || eup_myeon_dong || '|' || COALESCE(ri_name,'') "
        "FROM bjd_regions "
        "WHERE SUBSTRING(bjd_code, 6, 5) <> '00000' "
        "ORDER BY bjd_code;",
        env,
    )

    targets: list[tuple[str, str]] = []
    for line in raw.splitlines():
        txt = line.strip().strip("()',\"")
        if "|" not in txt:
            continue
        parts = [p.strip() for p in txt.split("|")]
        if len(parts) == 4 and len(parts[0]) == 10 and parts[0].isdigit():
            code, sgg, emd, ri = parts
            prefix = f"{sgg} {emd} {ri}".strip() if ri else f"{sgg} {emd}".strip()
            targets.append((code, prefix))

    done_set: set[str] = set()
    if CHECKPOINT_FILE.exists():
        try:
            done_set = set(json.loads(CHECKPOINT_FILE.read_text(encoding="utf-8")))
        except Exception:
            done_set = set()

    pending = [(c, p) for c, p in targets if c not in done_set]
    print(f"1) 제주 전역 필지 수집 시작: 전체 {len(targets)}개 법정동·리 중 미처리 {len(pending)}개")

    buffer: list[tuple] = []
    total_inserted = 0
    completed = 0
    errors: list[str] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        fut_map = {pool.submit(fetch_dong_parcels, vworld_key, c, p): c for c, p in pending}
        for fut in concurrent.futures.as_completed(fut_map):
            completed += 1
            bjd_cd, rows, err = fut.result()
            if err:
                errors.append(f"{bjd_cd}: {err}")
                continue
            buffer.extend(rows)
            done_set.add(bjd_cd)

            if len(buffer) >= 40000 or completed == len(pending):
                if buffer:
                    bulk_copy_parcels(buffer, env)
                    total_inserted += len(buffer)
                    buffer.clear()
                CHECKPOINT_FILE.parent.mkdir(parents=True, exist_ok=True)
                CHECKPOINT_FILE.write_text(json.dumps(sorted(done_set)), encoding="utf-8")
                print(f"   진행: {completed}/{len(pending)} 법정동 완료 | 이번 세션 적재 누적: {total_inserted:,}필지", flush=True)

    if errors:
        print(f"   [경고] 수집 실패 법정동 ({len(errors)}개): {errors[:5]}")

    print("2) real_transactions 비마스킹 지번(7.1만 건) <-> parcels(19자리 PNU) 일괄 매칭 중...")
    match_out = run_sql(
        """
-- 1차: 기존 캐시/수집된 parcels와 정확히 일치하는 지번 연결
WITH parsed_tx AS (
    SELECT
        tx_id,
        bjd_code,
        (jibun_raw LIKE '산%' OR jibun_raw LIKE '임%') AS is_mtn,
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
        tx_id,
        bjd_code,
        is_mtn,
        bun,
        ji,
        jibun_raw,
        bjd_code || (CASE WHEN is_mtn THEN '2' ELSE '1' END) || bun || ji AS calc_pnu
    FROM parsed_tx
),
-- 토지특성 스냅샷 이후 신축·분할된 신규 필지가 실거래에 있을 경우 FK 무결성을 위해 기본 필지 행 보충
missing_parcels AS (
    INSERT INTO parcels (pnu, bjd_code, is_mountain, bun, ji, jibun_text, synced_at, updated_at)
    SELECT DISTINCT ON (w.calc_pnu)
        w.calc_pnu,
        w.bjd_code,
        w.is_mtn,
        w.bun,
        w.ji,
        TRIM(COALESCE(b.sigungu_name, '') || ' ' || b.eup_myeon_dong || COALESCE(' ' || b.ri_name, '') || ' ' || w.jibun_raw),
        NOW(),
        NOW()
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

SELECT
    (SELECT COUNT(*) FROM parcels) AS total_parcels,
    (SELECT COUNT(*) FILTER (WHERE is_mountain) FROM parcels) AS mountain_parcels,
    (SELECT COUNT(pnu) FROM real_transactions) AS matched_tx_pnu_cnt;
""",
        env,
    )
    print(match_out)
    print("제주 전역 필지 적재 및 실거래 PNU 연결 완료!")


if __name__ == "__main__":
    main()
