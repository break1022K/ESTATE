r"""
[제주 전역 건축물대장 전량 적재] 국토부 건축HUB 총괄표제부(RECAP) · 표제부(TITLE) 법정동 묶음 수집
- 대상: 제주특별자치도 전체 196개 법정동·리 실제 건축물대장 (실거래 다발 지역 우선 순차 수집)
- 특징:
  1) numOfRows=100 페이징 전수 수집 + 503/429 지수 백오프 자동 재시도
  2) 공공데이터포털 일일 트래픽 한도(코드 22) 도달 시 즉시 수집분까지 안전 커밋 및 체크포인트 저장
  3) PostgreSQL \copy 고속 스테이징 적재 후 real_transactions.mgm_bldrgst_pk(대표 건축물 PK) 일괄 매칭

실행 방법:
  python scripts/05b_load_all_buildings.py
"""

from __future__ import annotations

import calendar
import concurrent.futures
import csv
import json
import os
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

from _db import DEFAULT_WIN_PSQL, ROOT_DIR, load_env, run_sql

CHECKPOINT_FILE = ROOT_DIR / "logs" / ".checkpoint_05b_buildings.json"
QUOTA_EXCEEDED = threading.Event()
RATE_LOCK = threading.Lock()
_LAST_REQ_TS = 0.0
MIN_REQ_INTERVAL = 0.095  # 초당 ~10.5회로 제한 (공공데이터포털 X-RateLimit-Limit: 20/sec 안전 구간)


def _throttle() -> None:
    global _LAST_REQ_TS
    with RATE_LOCK:
        now = time.monotonic()
        wait = MIN_REQ_INTERVAL - (now - _LAST_REQ_TS)
        if wait > 0:
            time.sleep(wait)
        _LAST_REQ_TS = time.monotonic()


class QuotaExceededError(RuntimeError):
    pass


def _clean_num(val: object, max_abs: float = 1e12) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if not s:
        return ""
    try:
        f = round(float(s), 4)
        if abs(f) >= max_abs:
            return ""
        return str(f)
    except ValueError:
        return ""


def _clean_int(val: object) -> int:
    try:
        n = int(float(str(val or "0").strip()))
        return max(-9999, min(99999999, n))
    except ValueError:
        return 0


def _fmt_date8(val: object) -> str:
    s = str(val or "").strip()
    if len(s) != 8 or not s.isdigit():
        return ""
    y, m, d = int(s[:4]), int(s[4:6]), int(s[6:8])
    if y < 1800 or y > 2100 or m < 1 or m > 12 or d < 1:
        return ""
    max_d = calendar.monthrange(y, m)[1]
    d = min(d, max_d)
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return ""


def _fetch_molit_page(enc_key: str, op: str, sigungu_cd: str, bjdong_cd: str, page: int) -> dict:
    if QUOTA_EXCEEDED.is_set():
        raise QuotaExceededError("일일 트래픽 한도 초과 감지됨")

    url = (
        f"https://apis.data.go.kr/1613000/BldRgstHubService/{op}"
        f"?serviceKey={enc_key}&sigunguCd={sigungu_cd}&bjdongCd={bjdong_cd}"
        f"&numOfRows=100&pageNo={page}&_type=json"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(6):
        _throttle()
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            if "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR" in raw or '"returnReasonCode": "22"' in raw:
                QUOTA_EXCEEDED.set()
                raise QuotaExceededError("공공데이터포털 일일 호출 한도 도달 (code=22)")
            return json.loads(raw)
        except QuotaExceededError:
            raise
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            if "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR" in body or '"22"' in body:
                QUOTA_EXCEEDED.set()
                raise QuotaExceededError("공공데이터포털 일일 호출 한도 도달 (code=22)")
            if e.code in (429, 502, 503, 504) and attempt < 5:
                time.sleep(2.5 * (attempt + 1))
                continue
            raise
        except Exception:
            if attempt < 4:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise
    return {}


def _extract_items(data: dict) -> tuple[int, list[dict]]:
    body = data.get("response", {}).get("body", {})
    total = _clean_int(body.get("totalCount"))
    items = body.get("items")
    if not isinstance(items, dict):
        return total, []
    it = items.get("item")
    if isinstance(it, list):
        return total, it
    if isinstance(it, dict):
        return total, [it]
    return total, []


def fetch_dong_buildings(enc_key: str, bjd_code: str, region_prefix: str) -> tuple[str, list[tuple], str | None]:
    sgg5, dong5 = bjd_code[:5], bjd_code[5:]
    rows_by_pk: dict[str, tuple] = {}

    try:
        for ltype, op in [("RECAP", "getBrRecapTitleInfo"), ("TITLE", "getBrTitleInfo")]:
            first = _fetch_molit_page(enc_key, op, sgg5, dong5, 1)
            total_cnt, batch = _extract_items(first)
            if total_cnt == 0:
                continue
            total_pages = (total_cnt + 99) // 100

            def consume(items: list[dict]) -> None:
                for it in items:
                    raw_pk = str(it.get("mgmBldrgstPk") or "").strip()
                    if not raw_pk:
                        continue
                    pk = f"R_{raw_pk}" if (ltype == "RECAP" and raw_pk in rows_by_pk) else raw_pk

                    bun_raw = str(it.get("bun") or "").strip()
                    ji_raw = str(it.get("ji") or "0").strip()
                    if not bun_raw.isdigit() or not ji_raw.isdigit():
                        continue
                    bun = bun_raw.zfill(4)[:4]
                    ji = ji_raw.zfill(4)[:4]
                    if bun == "0000":
                        continue

                    plat_gb = str(it.get("platGbCd") or "0").strip()
                    is_mtn = plat_gb == "1"
                    pnu_gb = "2" if is_mtn else "1"
                    pnu = f"{bjd_code}{pnu_gb}{bun}{ji}"

                    plat_s = _clean_num(it.get("platArea"))
                    arch_s = _clean_num(it.get("archArea"))
                    tot_s = _clean_num(it.get("totArea"))
                    vl_est_s = _clean_num(it.get("vlRatEstmTotArea"))
                    bcr_f = float(_clean_num(it.get("bcRat"), 1e7) or 0.0)
                    far_f = float(_clean_num(it.get("vlRat"), 1e7) or 0.0)
                    if bcr_f == 0.0 and plat_s and arch_s and float(plat_s) > 0:
                        calc_bcr = round((float(arch_s) / float(plat_s)) * 100.0, 4)
                        if calc_bcr < 1e7:
                            bcr_f = calc_bcr

                    parking = (
                        _clean_int(it.get("indrAutoUtcnt"))
                        + _clean_int(it.get("oudrAutoUtcnt"))
                        + _clean_int(it.get("indrMechUtcnt"))
                        + _clean_int(it.get("oudrMechUtcnt"))
                    )

                    b_i, j_i = int(bun), int(ji)
                    num_part = f"{b_i}-{j_i}" if j_i > 0 else f"{b_i}"
                    jibun_stub = f"{region_prefix} {'산 ' if is_mtn else ''}{num_part}".strip()[:40]
                    road_addr = (it.get("newPlatPlc") or "").strip()[:200]

                    rows_by_pk[pk] = (
                        pk[:33],
                        pnu,
                        bjd_code,
                        "true" if is_mtn else "false",
                        bun,
                        ji,
                        jibun_stub,
                        road_addr,
                        ltype,
                        (it.get("bldNm") or "").strip()[:100],
                        (it.get("dongNm") or "").strip()[:50],
                        (it.get("mainPurpsCdNm") or "").strip()[:80],
                        plat_s,
                        arch_s,
                        tot_s,
                        vl_est_s,
                        str(bcr_f),
                        str(far_f),
                        (it.get("strctCdNm") or "").strip()[:60],
                        str(_clean_int(it.get("grndFlrCnt"))),
                        str(_clean_int(it.get("ugrndFlrCnt"))),
                        _clean_num(it.get("heit"), 1e6),
                        str(_clean_int(it.get("hhldCnt"))),
                        str(max(1, _clean_int(it.get("mainBldCnt")) or 1)),
                        _fmt_date8(it.get("useAprDay")),
                        str(parking),
                    )

            consume(batch)
            for p in range(2, total_pages + 1):
                time.sleep(0.03)
                d = _fetch_molit_page(enc_key, op, sgg5, dong5, p)
                _, b_items = _extract_items(d)
                if not b_items:
                    break
                consume(b_items)

        return bjd_code, list(rows_by_pk.values()), None
    except QuotaExceededError as qe:
        return bjd_code, list(rows_by_pk.values()), f"QUOTA:{qe}"
    except Exception as e:
        return bjd_code, [], f"{type(e).__name__}: {e}"


def bulk_copy_buildings(rows: list[tuple], env: dict[str, str]) -> None:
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
CREATE TEMP TABLE _stg_bld (
    mgm_bldrgst_pk VARCHAR(33),
    pnu VARCHAR(19),
    bjd_code VARCHAR(10),
    is_mountain BOOLEAN,
    bun VARCHAR(4),
    ji VARCHAR(4),
    jibun_stub VARCHAR(40),
    road_address VARCHAR(200),
    ledger_type VARCHAR(10),
    building_name VARCHAR(100),
    dong_name VARCHAR(50),
    main_purpose VARCHAR(80),
    plat_area_sqm NUMERIC(18,2),
    arch_area_sqm NUMERIC(18,2),
    tot_area_sqm NUMERIC(18,2),
    vl_rat_estm_tot_area_sqm NUMERIC(18,2),
    cur_bcr_pct NUMERIC(12,4),
    cur_far_pct NUMERIC(12,4),
    main_structure VARCHAR(60),
    grnd_flr_cnt INT,
    ugrnd_flr_cnt INT,
    height_m NUMERIC(10,2),
    hhld_cnt INT,
    dong_cnt INT,
    use_apr_date DATE,
    total_parking_cnt INT
) ON COMMIT DROP;

\\copy _stg_bld FROM '{csv_posix}' WITH (FORMAT csv, NULL '');

-- 신축·분할 등으로 parcels에 없는 PNU 보충 및 도로명주소 보강
INSERT INTO parcels (pnu, bjd_code, is_mountain, bun, ji, jibun_text, road_address, synced_at, updated_at)
SELECT DISTINCT ON (s.pnu)
    s.pnu, s.bjd_code, s.is_mountain, s.bun, s.ji, s.jibun_stub, s.road_address, NOW(), NOW()
FROM _stg_bld s
WHERE char_length(s.pnu) = 19
ORDER BY s.pnu, s.road_address DESC NULLS LAST
ON CONFLICT (pnu) DO UPDATE SET
    road_address = COALESCE(parcels.road_address, EXCLUDED.road_address);

INSERT INTO building_ledgers (
    mgm_bldrgst_pk, pnu, ledger_type, building_name, dong_name, main_purpose,
    plat_area_sqm, arch_area_sqm, tot_area_sqm, vl_rat_estm_tot_area_sqm,
    cur_bcr_pct, cur_far_pct, main_structure, grnd_flr_cnt, ugrnd_flr_cnt,
    height_m, hhld_cnt, dong_cnt, use_apr_date, total_parking_cnt, synced_at
)
SELECT DISTINCT ON (mgm_bldrgst_pk)
    mgm_bldrgst_pk, pnu, ledger_type, building_name, dong_name, main_purpose,
    plat_area_sqm, arch_area_sqm, tot_area_sqm, vl_rat_estm_tot_area_sqm,
    cur_bcr_pct, cur_far_pct, main_structure, grnd_flr_cnt, ugrnd_flr_cnt,
    height_m, hhld_cnt, dong_cnt, use_apr_date, total_parking_cnt, NOW()
FROM _stg_bld
WHERE char_length(pnu) = 19
ORDER BY mgm_bldrgst_pk
ON CONFLICT (mgm_bldrgst_pk) DO UPDATE SET
    building_name = COALESCE(EXCLUDED.building_name, building_ledgers.building_name),
    main_purpose = COALESCE(EXCLUDED.main_purpose, building_ledgers.main_purpose),
    plat_area_sqm = COALESCE(EXCLUDED.plat_area_sqm, building_ledgers.plat_area_sqm),
    arch_area_sqm = COALESCE(EXCLUDED.arch_area_sqm, building_ledgers.arch_area_sqm),
    tot_area_sqm = COALESCE(EXCLUDED.tot_area_sqm, building_ledgers.tot_area_sqm),
    cur_bcr_pct = COALESCE(EXCLUDED.cur_bcr_pct, building_ledgers.cur_bcr_pct),
    cur_far_pct = COALESCE(EXCLUDED.cur_far_pct, building_ledgers.cur_far_pct),
    synced_at = NOW();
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
            raise RuntimeError(f"건축물대장 벌크 적재 실패: {proc.stderr}")
    finally:
        csv_path.unlink(missing_ok=True)
        sql_path.unlink(missing_ok=True)


def main() -> None:
    env = load_env()
    pub_key = env["PUBLIC_DATA_API_KEY"].strip()
    enc_key = pub_key if "%" in pub_key else urllib.parse.quote(pub_key, safe="")

    # 실거래 건수가 많은 핵심 법정동·리부터 우선 수집
    raw = run_sql(
        """
        SELECT
            b.bjd_code || '|' || COALESCE(b.sigungu_name,'') || '|' || b.eup_myeon_dong || '|' || COALESCE(b.ri_name,'')
        FROM bjd_regions b
        LEFT JOIN (
            SELECT bjd_code, COUNT(*) AS cnt FROM real_transactions GROUP BY bjd_code
        ) t ON t.bjd_code = b.bjd_code
        WHERE SUBSTRING(b.bjd_code, 6, 5) <> '00000'
        ORDER BY COALESCE(t.cnt, 0) DESC, b.bjd_code ASC;
        """,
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
    print(f"1) 제주 전역 건축물대장(총괄표제부·표제부) 수집 시작: 전체 {len(targets)}개 중 미처리 {len(pending)}개")

    buffer: list[tuple] = []
    total_inserted = 0
    completed = 0
    errors: list[str] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        fut_map = {pool.submit(fetch_dong_buildings, enc_key, c, p): c for c, p in pending}
        for fut in concurrent.futures.as_completed(fut_map):
            completed += 1
            bjd_cd, rows, err = fut.result()
            if rows:
                buffer.extend(rows)
            if err:
                if err.startswith("QUOTA:"):
                    errors.append(f"{bjd_cd}: 일일 호출 한도 도달")
                else:
                    errors.append(f"{bjd_cd}: {err}")
            else:
                done_set.add(bjd_cd)

            if len(buffer) >= 1500 or completed == len(pending) or QUOTA_EXCEEDED.is_set():
                if buffer:
                    bulk_copy_buildings(buffer, env)
                    total_inserted += len(buffer)
                    buffer.clear()
                CHECKPOINT_FILE.parent.mkdir(parents=True, exist_ok=True)
                CHECKPOINT_FILE.write_text(json.dumps(sorted(done_set)), encoding="utf-8")
                print(
                    f"   진행: {completed}/{len(pending)} 법정동 처리 (완료 {len(done_set)}/{len(targets)}) | 누적 적재: {total_inserted:,}동",
                    flush=True,
                )

    if QUOTA_EXCEEDED.is_set():
        print("   [안내] 공공데이터포털 일일 트래픽 한도에 도달하여 오늘 수집분까지 커밋·체크포인트 저장했습니다. (재실행 시 이어받기)")
    elif errors:
        print(f"   [경고] 일부 법정동 일시 오류 ({len(errors)}건, 재실행 시 자동 재시도): {errors[:5]}")

    print("2) real_transactions.mgm_bldrgst_pk <-> building_ledgers(총괄표제부/대표동 우선) 일괄 연결 중...")
    link_out = run_sql(
        """
UPDATE real_transactions t
SET mgm_bldrgst_pk = rep.mgm_bldrgst_pk
FROM (
    SELECT DISTINCT ON (pnu)
        pnu,
        mgm_bldrgst_pk
    FROM building_ledgers
    ORDER BY pnu, (ledger_type = 'RECAP') DESC, tot_area_sqm DESC NULLS LAST
) rep
WHERE t.pnu = rep.pnu
  AND t.property_type <> 'LAND'
  AND t.mgm_bldrgst_pk IS NULL;

SELECT
    (SELECT COUNT(*) FROM building_ledgers) AS total_buildings,
    (SELECT COUNT(*) FILTER (WHERE ledger_type = 'RECAP') FROM building_ledgers) AS recap_cnt,
    (SELECT COUNT(mgm_bldrgst_pk) FROM real_transactions) AS matched_tx_bld_pk_cnt;
""",
        env,
    )
    print(link_out)
    print("제주 전역 건축물대장 적재 및 실거래 건물 PK 연결 완료!")


if __name__ == "__main__":
    main()
