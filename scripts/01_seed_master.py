"""
[1순위 실행] 기준 코드 마스터 시드 적재 스크립트
- 적재 테이블:
  1) bjd_regions           : 브이월드 행정구역 API(읍면동 74 + 법정리 122 + 도/시 3 = 총 199개 제주 10자리 법정동코드)
  2) jeju_ordinance_limits : 「제주특별자치도 도시계획 조례」 제53조(건폐율)·제61조(용적률) 용도지역·취락지구 상한 23종

실행 방법:
  python scripts/01_seed_master.py
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request

from _db import load_env, run_sql, sql_literal

# 「제주특별자치도 도시계획 조례」 제53조(건폐율) 및 제61조(용적률) 기준
JEJU_ORDINANCE_SEED: list[tuple[str, str, float, float, str]] = [
    # (ordinance_zone_code, zone_name, max_bcr_pct, max_far_pct, ordinance_ref)
    ("UQA111", "제1종전용주거지역", 40.0, 80.0, "제주특별자치도 도시계획 조례 제53조·제61조 (3층 이하)"),
    ("UQA112", "제2종전용주거지역", 40.0, 120.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQA121", "제1종일반주거지역", 60.0, 200.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQA122", "제2종일반주거지역", 60.0, 250.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQA123", "제3종일반주거지역", 50.0, 300.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQA130", "준주거지역", 60.0, 500.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQA210", "중심상업지역", 80.0, 1500.0, "제주특별자치도 도시계획 조례 제53조·제61조 (시행령 90%에서 조례 강화)"),
    ("UQA220", "일반상업지역", 80.0, 1000.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQA230", "근린상업지역", 70.0, 900.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQA240", "유통상업지역", 70.0, 700.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQA310", "전용공업지역", 70.0, 250.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQA320", "일반공업지역", 70.0, 300.0, "제주특별자치도 도시계획 조례 제53조·제61조 (공장·창고 외 60%)"),
    ("UQA330", "준공업지역", 70.0, 300.0, "제주특별자치도 도시계획 조례 제53조·제61조 (공장·창고 외 60%)"),
    ("UQA410", "보전녹지지역", 20.0, 60.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQA420", "생산녹지지역", 20.0, 60.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQA430", "자연녹지지역", 20.0, 80.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQB100", "보전관리지역", 20.0, 60.0, "제주특별자치도 도시계획 조례 제53조·제61조 (3층 이하)"),
    ("UQB200", "생산관리지역", 20.0, 80.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQB300", "계획관리지역", 40.0, 80.0, "제주특별자치도 도시계획 조례 제53조·제61조 (4층 이하, 지구단위계획 시 100%)"),
    ("UQC001", "농림지역", 20.0, 50.0, "제주특별자치도 도시계획 조례 제53조·제61조 (농업용 건축물 건폐율 40% 완화 가능)"),
    ("UQD001", "자연환경보전지역", 20.0, 50.0, "제주특별자치도 도시계획 조례 제53조·제61조"),
    ("UQG110_GREEN", "자연취락지구(녹지지역)", 50.0, 100.0, "제주특별자치도 도시계획 조례 취락지구 특례 (녹지 내 건폐율 50%·용적률 100%)"),
    ("UQG110_MGMT", "자연취락지구(관리지역)", 60.0, 100.0, "제주특별자치도 도시계획 조례 취락지구 특례 (관리 내 건폐율 60%·용적률 100%)"),
]


def _fetch_vworld_features(vworld_key: str, dataset: str, filter_col: str) -> list[dict]:
    params = {
        "service": "data",
        "request": "GetFeature",
        "data": dataset,
        "key": vworld_key,
        "domain": "localhost",
        "format": "json",
        "geometry": "false",
        "size": "1000",
        "attrFilter": f"{filter_col}:like:50",
    }
    url = "https://api.vworld.kr/req/data?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    resp_obj = payload.get("response", {})
    if resp_obj.get("status") != "OK":
        raise RuntimeError(f"V-World {dataset} 조회 실패: {resp_obj}")
    return resp_obj.get("result", {}).get("featureCollection", {}).get("features", [])


def fetch_jeju_bjd_rows(vworld_key: str) -> list[tuple[str, str, str | None, str, str | None]]:
    """
    (bjd_code, sido_name, sigungu_name, eup_myeon_dong, ri_name) 튜플 리스트 반환.
    - 도/행정시 상위 코드 3종 (5000000000, 5011000000, 5013000000)
    - 읍·면·동 8자리 + '00' -> 10자리 법정동코드 74종
    - 법정리 10자리 코드 122종 (카카오 주소검색 b_code 및 19자리 PNU 앞 10자리와 1:1 매칭)
    """
    rows: dict[str, tuple[str, str, str | None, str, str | None]] = {
        "5000000000": ("5000000000", "제주특별자치도", None, "제주전체", None),
        "5011000000": ("5011000000", "제주특별자치도", "제주시", "제주시전체", None),
        "5013000000": ("5013000000", "제주특별자치도", "서귀포시", "서귀포시전체", None),
    }

    # 1) 읍·면·동 (8자리 -> 10자리 '00' 패딩)
    emd_map: dict[str, str] = {}
    for feat in _fetch_vworld_features(vworld_key, "LT_C_ADEMD_INFO", "emd_cd"):
        props = feat.get("properties", {})
        emd_cd8 = str(props.get("emd_cd", "")).strip()
        full_nm = str(props.get("full_nm", "")).strip()
        emd_nm = str(props.get("emd_kor_nm", "")).strip()
        if len(emd_cd8) != 8:
            continue
        bjd_code = emd_cd8 + "00"
        parts = full_nm.split()
        sido = parts[0] if len(parts) >= 1 else "제주특별자치도"
        sigungu = parts[1] if len(parts) >= 2 else ("제주시" if emd_cd8.startswith("50110") else "서귀포시")
        emd_map[emd_cd8] = emd_nm
        rows[bjd_code] = (bjd_code, sido, sigungu, emd_nm, None)

    # 2) 읍·면 산하 법정리 (10자리 그대로)
    for feat in _fetch_vworld_features(vworld_key, "LT_C_ADRI_INFO", "li_cd"):
        props = feat.get("properties", {})
        li_cd10 = str(props.get("li_cd", "")).strip()
        full_nm = str(props.get("full_nm", "")).strip()
        li_nm = str(props.get("li_kor_nm", "")).strip()
        if len(li_cd10) != 10:
            continue
        parts = full_nm.split()
        sido = parts[0] if len(parts) >= 1 else "제주특별자치도"
        sigungu = parts[1] if len(parts) >= 2 else ("제주시" if li_cd10.startswith("50110") else "서귀포시")
        emd_nm = parts[2] if len(parts) >= 3 else emd_map.get(li_cd10[:8], "")
        rows[li_cd10] = (li_cd10, sido, sigungu, emd_nm, li_nm)

    return [rows[k] for k in sorted(rows.keys())]


def main() -> None:
    env = load_env()
    vworld_key = env.get("VWORLD_API_KEY", "").strip()
    if not vworld_key:
        raise RuntimeError(".env 파일에 VWORLD_API_KEY가 비어 있습니다.")

    print("1) V-World API에서 제주특별자치도 공식 법정동(읍·면·동·리) 10자리 코드 수집 중...")
    bjd_rows = fetch_jeju_bjd_rows(vworld_key)
    print(f"   -> 수집 완료: 총 {len(bjd_rows)}개 법정동 코드")

    sql_lines = ["BEGIN;"]

    # Upsert bjd_regions
    bjd_values = ",\n    ".join(
        f"({sql_literal(code)}, {sql_literal(sido)}, {sql_literal(sigungu)}, {sql_literal(emd)}, {sql_literal(ri)}, TRUE)"
        for code, sido, sigungu, emd, ri in bjd_rows
    )
    sql_lines.append(
        f"""
INSERT INTO bjd_regions (bjd_code, sido_name, sigungu_name, eup_myeon_dong, ri_name, is_active)
VALUES
    {bjd_values}
ON CONFLICT (bjd_code) DO UPDATE SET
    sido_name = EXCLUDED.sido_name,
    sigungu_name = EXCLUDED.sigungu_name,
    eup_myeon_dong = EXCLUDED.eup_myeon_dong,
    ri_name = EXCLUDED.ri_name,
    is_active = TRUE;
"""
    )

    # Upsert jeju_ordinance_limits
    ord_values = ",\n    ".join(
        f"({sql_literal(code)}, {sql_literal(name)}, {bcr}, {far}, {sql_literal(ref)})"
        for code, name, bcr, far, ref in JEJU_ORDINANCE_SEED
    )
    sql_lines.append(
        f"""
INSERT INTO jeju_ordinance_limits (ordinance_zone_code, zone_name, max_bcr_pct, max_far_pct, ordinance_ref)
VALUES
    {ord_values}
ON CONFLICT (ordinance_zone_code) DO UPDATE SET
    zone_name = EXCLUDED.zone_name,
    max_bcr_pct = EXCLUDED.max_bcr_pct,
    max_far_pct = EXCLUDED.max_far_pct,
    ordinance_ref = EXCLUDED.ordinance_ref;
"""
    )

    sql_lines.append("COMMIT;")
    sql_lines.append(
        "SELECT 'bjd_regions' AS table_name, COUNT(*) AS row_cnt FROM bjd_regions "
        "UNION ALL SELECT 'jeju_ordinance_limits', COUNT(*) FROM jeju_ordinance_limits;"
    )

    print("2) PostgreSQL estate DB에 기준 코드(bjd_regions, jeju_ordinance_limits) 적재 중...")
    out = run_sql("\n".join(sql_lines), env)
    print(out)
    print("기준 마스터 데이터 적재 완료!")


if __name__ == "__main__":
    main()
