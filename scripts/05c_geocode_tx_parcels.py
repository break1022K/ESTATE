r"""
[실거래 발생 전체 고유 필지 위·경도 적재] 카카오 로컬 주소검색 API 기반 일괄 지오코딩
- 대상: real_transactions에 연결된 고유 필지(약 5,100곳) 중 아직 lat/lng가 없는 필지 전량
- 효과: 제주 전역 어디를 조회하든 반경 100m -> 200m -> 500m -> 1km 유사거래 지도 핀이 즉시 표시됨

실행 방법:
  python scripts/05c_geocode_tx_parcels.py
"""

from __future__ import annotations

import concurrent.futures
import csv
import json
import os
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

from _db import DEFAULT_WIN_PSQL, load_env, run_sql


def geocode_one(kakao_key: str, pnu: str, jibun_query: str) -> tuple[str, str, str, str]:
    url = "https://dapi.kakao.com/v2/local/search/address.json?" + urllib.parse.urlencode({"query": f"제주특별자치도 {jibun_query}" if not jibun_query.startswith("제주") else jibun_query})
    req = urllib.request.Request(url, headers={"Authorization": f"KakaoAK {kakao_key}"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                docs = json.loads(resp.read().decode("utf-8")).get("documents", [])
            if docs:
                d = docs[0]
                lat = str(d.get("y") or "")
                lng = str(d.get("x") or "")
                road = ((d.get("road_address") or {}).get("address_name") or "")[:200]
                if lat and lng:
                    return pnu, lat, lng, road
            return pnu, "", "", ""
        except Exception:
            if attempt < 2:
                time.sleep(0.4 * (attempt + 1))
                continue
    return pnu, "", "", ""


def bulk_update_coords(rows: list[tuple[str, str, str, str]], env: dict[str, str]) -> None:
    valid = [r for r in rows if r[1] and r[2]]
    if not valid:
        return
    u = urllib.parse.urlparse(env["DATABASE_URL"].strip())
    psql_bin = str(DEFAULT_WIN_PSQL)
    proc_env = os.environ.copy()
    proc_env["PGPASSWORD"] = urllib.parse.unquote(u.password or "")
    proc_env["PGCLIENTENCODING"] = "UTF8"

    with tempfile.NamedTemporaryFile("w", suffix=".csv", encoding="utf-8", newline="", delete=False) as cf:
        writer = csv.writer(cf)
        for r in valid:
            writer.writerow(r)
        csv_path = Path(cf.name)

    csv_posix = str(csv_path).replace("\\", "/")
    sql = f"""
BEGIN;
CREATE TEMP TABLE _stg_coords (
    pnu VARCHAR(19),
    lat DOUBLE PRECISION,
    lng DOUBLE PRECISION,
    road_address VARCHAR(200)
) ON COMMIT DROP;

\\copy _stg_coords FROM '{csv_posix}' WITH (FORMAT csv, NULL '');

UPDATE parcels p
SET
    lat = s.lat,
    lng = s.lng,
    road_address = COALESCE(p.road_address, s.road_address),
    updated_at = NOW()
FROM _stg_coords s
WHERE p.pnu = s.pnu;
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
            raise RuntimeError(f"좌표 벌크 업데이트 실패: {proc.stderr}")
    finally:
        csv_path.unlink(missing_ok=True)
        sql_path.unlink(missing_ok=True)


def main() -> None:
    env = load_env()
    kakao_key = env["KAKAO_REST_API_KEY"].strip()

    raw = run_sql(
        """
        SELECT DISTINCT p.pnu || '|' || p.jibun_text
        FROM parcels p
        WHERE p.lat IS NULL
          AND EXISTS (SELECT 1 FROM real_transactions t WHERE t.pnu = p.pnu)
        ORDER BY 1;
        """,
        env,
    )

    targets: list[tuple[str, str]] = []
    for line in raw.splitlines():
        txt = line.strip().strip("()',\"")
        if "|" not in txt:
            continue
        pnu, jtxt = txt.split("|", 1)
        pnu = pnu.strip()
        if len(pnu) == 19 and pnu.isdigit():
            targets.append((pnu, jtxt.strip()))

    print(f"실거래 발생 고유 필지 위·경도 변환 시작: 총 {len(targets):,}필지 (카카오 로컬 API)")
    if not targets:
        print("변환할 미지오코딩 실거래 필지가 없습니다.")
        return

    buf: list[tuple[str, str, str, str]] = []
    done = 0
    matched = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(geocode_one, kakao_key, pnu, jtxt) for pnu, jtxt in targets]
        for fut in concurrent.futures.as_completed(futs):
            done += 1
            res = fut.result()
            if res[1] and res[2]:
                matched += 1
                buf.append(res)
            if len(buf) >= 1000 or done == len(targets):
                if buf:
                    bulk_update_coords(buf, env)
                    buf.clear()
                print(f"   진행: {done:,}/{len(targets):,} 완료 (좌표 매칭 성공: {matched:,}필지)", flush=True)

    out = run_sql(
        """
        SELECT
            COUNT(*) FILTER (WHERE lat IS NOT NULL) AS geocoded_parcels,
            (SELECT COUNT(*) FROM real_transactions t JOIN parcels p ON p.pnu = t.pnu WHERE p.lat IS NOT NULL) AS geocoded_tx_rows
        FROM parcels;
        """,
        env,
    )
    print(out)
    print("실거래 필지 위·경도 일괄 적재 완료!")


if __name__ == "__main__":
    main()
