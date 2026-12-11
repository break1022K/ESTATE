"""
[2순위 실행] 제주 환경유해시설 · 축산농가 현황 CSV 적재 스크립트
- 적재 테이블: env_hazard_facilities
- 처리 대상 (data/ 폴더 자동 스캔):
  1) *환경오염물질배출시설사업장현황*.csv (개별 도로명주소 -> 카카오 API 좌표 변환 -> 반경 1km 거리검색 지원)
  2) *양돈농가현황*.csv / *가축분뇨배출시설*.csv / *악취배출시설*.csv (추후 data/에 추가 시 개별 좌표 자동 변환 적재)
  3) *읍면동별_돼지_농가*.csv / *읍면동별_소_농가*.csv (읍·면·동 8자리 코드 + '00' -> bjd_code 단위 축산 밀집 경고 적재)

실행 방법:
  python scripts/02_load_env_hazards.py
"""

from __future__ import annotations

import csv
import io
import json
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

from _db import ROOT_DIR, load_env, run_sql, sql_literal

DATA_DIR = ROOT_DIR / "data"


def read_csv_auto(path: Path) -> list[dict[str, str]]:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp949", "euc-kr"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("cp949", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in reader]


def kakao_geocode(address: str, kakao_key: str) -> tuple[float | None, float | None, str | None]:
    """도로명/지번 주소 -> (lat, lng, 10자리 bjd_code). 실패 시 keyword 검색 폴백."""
    if not address:
        return None, None, None

    url = "https://dapi.kakao.com/v2/local/search/address.json?" + urllib.parse.urlencode({"query": address})
    req = urllib.request.Request(url, headers={"Authorization": f"KakaoAK {kakao_key}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            docs = json.loads(resp.read().decode("utf-8")).get("documents", [])
        if docs:
            d = docs[0]
            b_code = (d.get("address") or {}).get("b_code") or ""
            bjd = b_code if len(b_code) == 10 else None
            return float(d["y"]), float(d["x"]), bjd
    except Exception:
        pass

    # 주소 검색 0건일 때 키워드 검색 폴백
    kw_url = "https://dapi.kakao.com/v2/local/search/keyword.json?" + urllib.parse.urlencode({"query": address})
    kw_req = urllib.request.Request(kw_url, headers={"Authorization": f"KakaoAK {kakao_key}"})
    try:
        with urllib.request.urlopen(kw_req, timeout=10) as resp:
            docs = json.loads(resp.read().decode("utf-8")).get("documents", [])
        if docs:
            d = docs[0]
            return float(d["y"]), float(d["x"]), None
    except Exception:
        pass

    return None, None, None


def get_valid_bjd_codes(env: dict[str, str]) -> set[str]:
    out = run_sql("SELECT bjd_code FROM bjd_regions;", env)
    codes = set()
    for line in out.splitlines():
        token = line.strip().strip("()', ")
        if len(token) == 10 and token.isdigit():
            codes.add(token)
    return codes


def calc_emission_risk(air_grade: str, water_grade: str) -> tuple[str, str]:
    a = int(air_grade) if air_grade.isdigit() else 0
    w = int(water_grade) if water_grade.isdigit() else 0
    if a > 0 and w > 0:
        htype = "AIR_AND_WASTEWATER"
    elif w > 0:
        htype = "WASTEWATER"
    else:
        htype = "AIR_EMISSION"

    nonzero = [g for g in (a, w) if g > 0]
    best = min(nonzero) if nonzero else 5
    if best <= 2:
        risk = "경고"
    elif best == 3:
        risk = "주의"
    else:
        risk = "확인필요"
    return htype, risk


def main() -> None:
    env = load_env()
    kakao_key = env.get("KAKAO_REST_API_KEY", "").strip()
    if not kakao_key:
        raise RuntimeError(".env 파일에 KAKAO_REST_API_KEY가 비어 있습니다.")

    valid_bjds = get_valid_bjd_codes(env)
    records: list[tuple] = []

    # 1) 개별 사업장 주소 보유 CSV (환경오염물질배출시설사업장현황 + 추후 양돈장/악취 개별 현황 CSV)
    point_patterns = [
        ("*환경오염물질배출시설사업장현황*.csv", "EMISSION"),
        ("*양돈농가현황*.csv", "PIG_FARM"),
        ("*가축분뇨배출시설*.csv", "PIG_FARM"),
        ("*악취배출시설*.csv", "ODOR"),
    ]
    for pattern, kind in point_patterns:
        for csv_path in sorted(DATA_DIR.glob(pattern)):
            rows = read_csv_auto(csv_path)
            print(f"[개별 좌표 변환] {csv_path.name} ({len(rows)}건)")
            for r in rows:
                name = (
                    r.get("시설명")
                    or r.get("사업장명")
                    or r.get("농장명")
                    or r.get("상호")
                    or "미상 시설"
                )
                addr = (
                    r.get("소재지")
                    or r.get("소재지도로명주소")
                    or r.get("도로명주소")
                    or r.get("소재지지번주소")
                    or r.get("지번주소")
                    or r.get("주소")
                    or ""
                )
                industry = r.get("업종별") or r.get("업종") or r.get("축종") or None
                air_g = r.get("대기종별") or None
                water_g = r.get("수질종별") or None
                base_dt = r.get("데이터기준일자") or None

                if kind == "EMISSION":
                    htype, risk = calc_emission_risk(air_g or "", water_g or "")
                elif kind == "PIG_FARM":
                    htype, risk = "PIG_FARM", "경고"
                else:
                    htype, risk = "ODOR", "주의"

                lat, lng, bjd = kakao_geocode(addr, kakao_key)
                if bjd not in valid_bjds:
                    bjd = None
                records.append((bjd, htype, name, addr or None, industry, air_g, water_g, risk, lat, lng, base_dt))

    # 2) 읍·면·동 단위 돼지/소 농가 밀집도 통계 CSV (f2, f3)
    for pattern, htype, label_animal in [
        ("*읍면동별_돼지_농가*.csv", "PIG_FARM_REGION", "양돈농가"),
        ("*읍면동별_소_농가*.csv", "CATTLE_FARM_REGION", "한·육우/젖소 농가"),
    ]:
        for csv_path in sorted(DATA_DIR.glob(pattern)):
            rows = read_csv_auto(csv_path)
            print(f"[읍면동 밀집 통계] {csv_path.name} ({len(rows)}건)")
            agg: dict[str, dict] = defaultdict(lambda: {"emd": "", "farms": 0, "heads": 0, "dt": None})
            for r in rows:
                cd8 = r.get("읍면동코드", "").strip()
                if len(cd8) != 8 or not cd8.isdigit():
                    continue
                bjd10 = cd8 + "00"
                farms = int(r.get("농가수") or 0)
                heads = int(r.get("사육두수") or 0)
                if farms <= 0 and heads <= 0:
                    continue
                entry = agg[bjd10]
                entry["emd"] = r.get("읍면동명", "")
                entry["farms"] += farms
                entry["heads"] += heads
                entry["dt"] = r.get("데이터기준일자") or entry["dt"]

            for bjd10, info in sorted(agg.items()):
                bjd_fk = bjd10 if bjd10 in valid_bjds else None
                farms = info["farms"]
                heads = info["heads"]
                fname = f"{info['emd']} 관내 {label_animal} {farms}호 ({heads:,}두)"
                if htype == "PIG_FARM_REGION":
                    risk = "경고" if (farms >= 10 or heads >= 10000) else "주의"
                else:
                    risk = "안내"
                records.append((bjd_fk, htype, fname, None, label_animal, None, None, risk, None, None, info["dt"]))

    if not records:
        print("적재할 환경시설 CSV 데이터가 없습니다.")
        return

    values_sql = ",\n    ".join(
        f"({sql_literal(bjd)}, {sql_literal(ht)}, {sql_literal(fn)}, {sql_literal(addr)}, "
        f"{sql_literal(ind)}, {sql_literal(ag)}, {sql_literal(wg)}, {sql_literal(rk)}, "
        f"{sql_literal(lat)}, {sql_literal(lng)}, {sql_literal(dt)})"
        for bjd, ht, fn, addr, ind, ag, wg, rk, lat, lng, dt in records
    )

    sql = f"""
BEGIN;
TRUNCATE TABLE env_hazard_facilities RESTART IDENTITY;
INSERT INTO env_hazard_facilities
    (bjd_code, hazard_type, facility_name, road_address, industry_type, air_grade, water_grade, risk_level, lat, lng, data_base_date)
VALUES
    {values_sql};
COMMIT;

SELECT hazard_type, COUNT(*) AS cnt, COUNT(lat) AS geocoded_cnt
FROM env_hazard_facilities
GROUP BY hazard_type
ORDER BY hazard_type;
"""
    out = run_sql(sql, env)
    print(out)
    print("env_hazard_facilities 적재 완료!")


if __name__ == "__main__":
    main()
