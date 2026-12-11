"""
[5순위 실행 & FastAPI 공용 모듈] 주소 기반 공적장부(토지·공시지가·규제·건축물대장·층별현황) 실시간 수집·DB 캐싱
- 적재 테이블:
  parcels, land_price_history, parcel_regulations, building_ledgers, building_floors, ai_parcel_briefings
  (+ real_transactions 내 비마스킹 지번 자동 PNU 매칭 업데이트)
- 핵심 규칙 반영:
  1) 일반 대지 vs 산(임야) 분기: PNU('1'/'2'), 건축물대장 platGbCd('0'/'1'), 실거래('123-4'/'산123-4')
  2) 카카오 주소검색 0건 시 지번 앞 '산 ' 자동 부착 1회 Fallback (+ 건물명 입력 시 키워드->주소 2단 검색)
  3) 건축물대장 0건(순수 임야·나대지)은 에러가 아닌 '토지 전용 필지'로 정상 적재

실행 방법:
  python scripts/05_warmup_parcels.py
  python scripts/05_warmup_parcels.py "제주시 내도7길 20"
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from _db import ParcelCodes, build_parcel_codes, load_env, run_sql, sql_literal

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

DEFAULT_WARMUP_QUERIES = [
    "제주시 내도7길 20",
    "제주시 아라일동 6140",
    "제주시 애월읍 소길리 산 15",
    "제주시 애월읍 봉성리 산 1",
    "노형아이파크",
    "서귀포시 색달동 2864-2",
    "제주시 조천읍 함덕리 1004-10",
]


def _http_json(url: str, headers: dict[str, str] | None = None, retries: int = 3) -> dict:
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "Mozilla/5.0"})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 502, 503, 504) and attempt < retries - 1:
                time.sleep(0.8 * (attempt + 1))
                continue
            return {}
        except Exception:
            if attempt < retries - 1:
                time.sleep(0.5)
                continue
            return {}
    return {}


def add_san_fallback_query(query: str) -> str | None:
    """일반 지번 검색 0건일 때 지번 번지 숫자 앞에 '산 '을 삽입한 재검색어 생성."""
    q = query.strip()
    if re.search(r"(?:^|\s)산\s*\d+", q):
        return None
    m = re.match(r"^(.+?[읍면동리가])\s+(\d+(?:-\d+)?)$", q)
    if m:
        return f"{m.group(1)} 산 {m.group(2)}"
    m2 = re.match(r"^(\d+(?:-\d+)?)$", q)
    if m2:
        return f"산 {m2.group(1)}"
    return None


def resolve_kakao_address(query: str, kakao_key: str) -> dict | None:
    headers = {"Authorization": f"KakaoAK {kakao_key}"}

    # 1) 기본 주소 검색
    url = "https://dapi.kakao.com/v2/local/search/address.json?" + urllib.parse.urlencode({"query": query})
    docs = _http_json(url, headers).get("documents", [])
    if docs and (docs[0].get("address") or {}).get("b_code"):
        return docs[0]

    # 2) 예외 규칙: 일반 지번 0건이면 지번 앞에 '산 '을 붙여 자동 1회 재검색 (Fallback)
    san_q = add_san_fallback_query(query)
    if san_q:
        url2 = "https://dapi.kakao.com/v2/local/search/address.json?" + urllib.parse.urlencode({"query": san_q})
        docs2 = _http_json(url2, headers).get("documents", [])
        if docs2 and (docs2[0].get("address") or {}).get("b_code"):
            return docs2[0]

    # 3) 건물명/단지명 검색어인 경우 키워드 검색 -> 추출된 지번 주소로 재검색
    kw_url = "https://dapi.kakao.com/v2/local/search/keyword.json?" + urllib.parse.urlencode({"query": f"제주 {query}" if "제주" not in query and "서귀포" not in query else query})
    kw_docs = _http_json(kw_url, headers).get("documents", [])
    for kd in kw_docs:
        addr_name = kd.get("address_name") or kd.get("road_address_name")
        if addr_name:
            url3 = "https://dapi.kakao.com/v2/local/search/address.json?" + urllib.parse.urlencode({"query": addr_name})
            docs3 = _http_json(url3, headers).get("documents", [])
            if docs3 and (docs3[0].get("address") or {}).get("b_code"):
                return docs3[0]
    return None


def fetch_elevation(lat: float | None, lng: float | None) -> float | None:
    if lat is None or lng is None:
        return None
    url = f"https://api.open-meteo.com/v1/elevation?latitude={lat:.6f}&longitude={lng:.6f}"
    data = _http_json(url, retries=2)
    elev_list = data.get("elevation")
    if isinstance(elev_list, list) and elev_list and elev_list[0] is not None:
        return round(float(elev_list[0]), 1)
    return None


def classify_law_category(reg_name: str) -> tuple[str, str | None]:
    grade_m = re.search(r"([1-5](?:-[12])?등급|제[1-5]종)", reg_name)
    grade = grade_m.group(1) if grade_m else None
    if any(k in reg_name for k in ("지하수", "경관보전", "생태계보전", "보전지구", "절대보전", "상대보전", "관리보전")):
        return "제주특별법", grade
    if any(k in reg_name for k in ("주거지역", "상업지역", "공업지역", "녹지지역", "관리지역", "농림지역", "자연환경보전", "도시지역", "취락지구", "지구단위계획", "고도지구", "개발진흥")):
        return "국토계획법", grade
    return "기타법령", grade


def extract_molit_items(data: dict) -> list[dict]:
    items = data.get("response", {}).get("body", {}).get("items")
    if not isinstance(items, dict):
        return []
    it = items.get("item")
    if isinstance(it, list):
        return it
    if isinstance(it, dict):
        return [it]
    return []


def fnum(val: object) -> float | None:
    if val is None or str(val).strip() == "":
        return None
    try:
        return round(float(val), 4)
    except (TypeError, ValueError):
        return None


def inum(val: object) -> int:
    try:
        return int(float(str(val).strip()))
    except (TypeError, ValueError):
        return 0


def fmt_date8(val: object) -> str | None:
    s = str(val or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return None


def ingest_parcel_by_address(query: str, env_map: dict[str, str] | None = None) -> dict:
    env = env_map or load_env()
    kakao_key = env["KAKAO_REST_API_KEY"].strip()
    vworld_key = env["VWORLD_API_KEY"].strip()
    pub_key = env["PUBLIC_DATA_API_KEY"].strip()
    enc_pub = pub_key if "%" in pub_key else urllib.parse.quote(pub_key, safe="")

    doc = resolve_kakao_address(query, kakao_key)
    if not doc:
        return {"ok": False, "query": query, "error": "카카오 주소 검색 결과 없음"}

    addr = doc.get("address") or {}
    road = doc.get("road_address") or {}
    b_code = addr.get("b_code", "")
    raw_jibun_tail = addr.get("address_name", "").split()[-1] if addr.get("address_name") else ""

    codes: ParcelCodes = build_parcel_codes(
        b_code,
        addr.get("main_address_no") or "0",
        addr.get("sub_address_no") or "0",
        kakao_mountain_yn=addr.get("mountain_yn"),
        raw_jibun=raw_jibun_tail if raw_jibun_tail.startswith(("산", "임")) else (query if query.strip().startswith(("산", "임")) else ""),
    )

    lat = float(doc["y"]) if doc.get("y") else None
    lng = float(doc["x"]) if doc.get("x") else None
    jibun_full = addr.get("address_name") or f"{codes.bjd_code} {codes.rtms_jibun}"
    road_full = road.get("address_name") or None

    # 1) 브이월드 토지특성속성조회 (최신 기준연도)
    lc_data = _http_json(
        "https://api.vworld.kr/ned/data/getLandCharacteristics?"
        + urllib.parse.urlencode({"key": vworld_key, "domain": "localhost", "pnu": codes.pnu, "format": "json", "numOfRows": "20"})
    )
    lc_fields = lc_data.get("landCharacteristicss", {}).get("field", [])
    lc_latest = sorted(lc_fields, key=lambda x: (x.get("stdrYear", ""), x.get("stdrMt", "")))[-1] if lc_fields else {}

    jimok = (lc_latest.get("lndcgrCodeNm") or ("임야" if codes.is_mountain else None))
    area_sqm = fnum(lc_latest.get("lndpclAr"))
    official_price = inum(lc_latest.get("pblntfPclnd")) or None
    road_access = lc_latest.get("roadSideCodeNm") or None
    terrain_height = lc_latest.get("tpgrphHgCodeNm") or None
    terrain_shape = lc_latest.get("tpgrphFrmCodeNm") or None
    zone_name_1 = (lc_latest.get("prposArea1Nm") or "").strip()
    requires_farmland = jimok in ("전", "답", "과수원")

    # 2) 브이월드 연도별 개별공시지가 이력
    lp_data = _http_json(
        "https://api.vworld.kr/ned/data/getIndvdLandPriceAttr?"
        + urllib.parse.urlencode({"key": vworld_key, "domain": "localhost", "pnu": codes.pnu, "format": "json", "numOfRows": "100"})
    )
    lp_by_year: dict[int, int] = {}
    for row in lp_data.get("indvdLandPrices", {}).get("field", []):
        yr = inum(row.get("stdrYear"))
        pr = inum(row.get("pblntfPclnd"))
        if yr >= 2000 and pr > 0:
            lp_by_year[yr] = pr
    if lp_by_year and not official_price:
        official_price = lp_by_year[max(lp_by_year.keys())]

    # 3) 브이월드 토지이용계획속성조회
    lu_data = _http_json(
        "https://api.vworld.kr/ned/data/getLandUseAttr?"
        + urllib.parse.urlencode({"key": vworld_key, "domain": "localhost", "pnu": codes.pnu, "format": "json", "numOfRows": "100"})
    )
    reg_set: dict[tuple[str, str], str | None] = {}
    has_natural_village = False
    for row in lu_data.get("landUses", {}).get("field", []):
        rname = (row.get("prposAreaDstrcCodeNm") or "").strip()
        if not rname:
            continue
        if "자연취락지구" in rname:
            has_natural_village = True
        if not zone_name_1 and rname in ZONE_NAME_TO_CODE:
            zone_name_1 = rname
        cat, grade = classify_law_category(rname)
        reg_set[(cat, rname[:100])] = grade

    ord_code = ZONE_NAME_TO_CODE.get(zone_name_1)
    if has_natural_village:
        if "녹지" in zone_name_1:
            ord_code = "UQG110_GREEN"
        elif "관리" in zone_name_1:
            ord_code = "UQG110_MGMT"

    # 4) 표고(해발 m) 조회
    elev_m = fetch_elevation(lat, lng)

    # 5) 국토부 건축HUB 총괄표제부 · 표제부 · 층별개요 조회
    molit_base_qs = urllib.parse.urlencode(
        {
            "sigunguCd": codes.bjd_code[:5],
            "bjdongCd": codes.bjd_code[5:],
            "platGbCd": codes.molit_plat_gb,
            "bun": codes.bun,
            "ji": codes.ji,
            "numOfRows": "50",
            "pageNo": "1",
            "_type": "json",
        }
    )
    recap_items = extract_molit_items(
        _http_json(f"https://apis.data.go.kr/1613000/BldRgstHubService/getBrRecapTitleInfo?serviceKey={enc_pub}&{molit_base_qs}")
    )
    title_items = extract_molit_items(
        _http_json(f"https://apis.data.go.kr/1613000/BldRgstHubService/getBrTitleInfo?serviceKey={enc_pub}&{molit_base_qs}")
    )
    floor_items = extract_molit_items(
        _http_json(f"https://apis.data.go.kr/1613000/BldRgstHubService/getBrFlrOulnInfo?serviceKey={enc_pub}&{molit_base_qs}")
    )

    bld_rows: list[tuple] = []
    seen_pks: set[str] = set()
    for ltype, items in [("RECAP", recap_items), ("TITLE", title_items)]:
        for it in items:
            raw_pk = str(it.get("mgmBldrgstPk") or "").strip()
            if not raw_pk:
                continue
            pk = f"{ltype}_{raw_pk}" if raw_pk in seen_pks else raw_pk
            seen_pks.add(pk)

            plat_a = fnum(it.get("platArea"))
            arch_a = fnum(it.get("archArea"))
            tot_a = fnum(it.get("totArea"))
            vl_est_a = fnum(it.get("vlRatEstmTotArea"))
            bcr = fnum(it.get("bcRat")) or 0.0
            far = fnum(it.get("vlRat")) or 0.0
            if bcr == 0.0 and plat_a and arch_a and plat_a > 0:
                bcr = round((arch_a / plat_a) * 100.0, 4)

            parking = (
                inum(it.get("indrAutoUtcnt"))
                + inum(it.get("oudrAutoUtcnt"))
                + inum(it.get("indrMechUtcnt"))
                + inum(it.get("oudrMechUtcnt"))
            )
            bld_rows.append(
                (
                    pk,
                    codes.pnu,
                    ltype,
                    (it.get("bldNm") or "").strip() or (road.get("building_name") or None),
                    (it.get("dongNm") or "").strip() or None,
                    (it.get("mainPurpsCdNm") or "").strip() or None,
                    plat_a,
                    arch_a,
                    tot_a,
                    vl_est_a,
                    bcr,
                    far,
                    (it.get("strctCdNm") or "").strip() or None,
                    inum(it.get("grndFlrCnt")),
                    inum(it.get("ugrndFlrCnt")),
                    fnum(it.get("heit")),
                    inum(it.get("hhldCnt")),
                    max(1, inum(it.get("mainBldCnt")) or 1),
                    fmt_date8(it.get("useAprDay")),
                    parking,
                )
            )

    valid_bld_pks = {r[0] for r in bld_rows}
    flr_rows: list[tuple] = []
    for fit in floor_items:
        raw_pk = str(fit.get("mgmBldrgstPk") or "").strip()
        if raw_pk in valid_bld_pks:
            flr_nm = (fit.get("flrNoNm") or str(fit.get("flrNo") or "")).strip() or "기타"
            purp = (fit.get("etcPurps") or fit.get("mainPurpsCdNm") or "").strip() or None
            f_area = fnum(fit.get("area"))
            flr_rows.append((raw_pk, flr_nm[:30], purp[:80] if purp else None, f_area))

    # 6) 기본 3줄 브리핑 요약 생성 (지정 AI API 연동 전에도 즉시 화면 바인딩 가능한 규칙 기반 초기 캐시)
    primary_bld = bld_rows[0] if bld_rows else None
    if primary_bld:
        line1 = f"[건축물 확인] 주용도 {primary_bld[5] or '일반건축물'} · 연면적 {primary_bld[8] or 0:,.1f}㎡ (사용승인 {primary_bld[18] or '미상'})."
        line2 = f"[건폐·용적] 현재 건폐율 {primary_bld[10]:.2f}% · 용적률 {primary_bld[11]:.2f}% ({zone_name_1 or '용도지역 확인'})."
    else:
        line1 = f"[토지 전용] 건축물대장 0건인 순수 토지·임야 필지 (지목: {jimok or '-'}, 면적: {area_sqm or 0:,.1f}㎡)."
        line2 = f"[입지·규제] {zone_name_1 or '용도지역 확인'} · 도로접면 {road_access or '-'} · 표고 {elev_m or '-'}m."
    line3 = (
        "[농지 주의] 지목이 농지(전·답·과수원)에 해당하여 잔금 전 농지취득자격증명 발급 확인이 필요합니다."
        if requires_farmland
        else f"[공시지가] 최신 개별공시지가 {(official_price or 0):,}원/㎡ 기준 필지입니다."
    )

    # 7) 트랜잭션 적재
    sql_parts = ["BEGIN;"]

    # bjd_code가 혹시 누락된 신규 리 코드일 경우 안전 보장
    sql_parts.append(
        f"""
INSERT INTO bjd_regions (bjd_code, sido_name, sigungu_name, eup_myeon_dong, is_active)
VALUES ({sql_literal(codes.bjd_code)}, '제주특별자치도', {sql_literal(addr.get('region_2depth_name') or '제주시')}, {sql_literal(addr.get('region_3depth_name') or '기타')}, TRUE)
ON CONFLICT (bjd_code) DO NOTHING;
"""
    )

    sql_parts.append(
        f"""
INSERT INTO parcels (
    pnu, bjd_code, ordinance_zone_code, is_mountain, bun, ji, jibun_text, road_address,
    jimok, area_sqm, official_price_sqm, road_access, terrain_height, terrain_shape,
    elevation_m, slope_grade, requires_farmland_cert, lat, lng, synced_at, updated_at
) VALUES (
    {sql_literal(codes.pnu)}, {sql_literal(codes.bjd_code)}, {sql_literal(ord_code)}, {sql_literal(codes.is_mountain)},
    {sql_literal(codes.bun)}, {sql_literal(codes.ji)}, {sql_literal(jibun_full[:40])}, {sql_literal(road_full)},
    {sql_literal(jimok)}, {sql_literal(area_sqm)}, {sql_literal(official_price)}, {sql_literal(road_access)},
    {sql_literal(terrain_height)}, {sql_literal(terrain_shape)}, {sql_literal(elev_m)}, {sql_literal(terrain_height)},
    {sql_literal(requires_farmland)}, {sql_literal(lat)}, {sql_literal(lng)}, NOW(), NOW()
)
ON CONFLICT (pnu) DO UPDATE SET
    ordinance_zone_code = EXCLUDED.ordinance_zone_code,
    jibun_text = EXCLUDED.jibun_text,
    road_address = COALESCE(EXCLUDED.road_address, parcels.road_address),
    jimok = COALESCE(EXCLUDED.jimok, parcels.jimok),
    area_sqm = COALESCE(EXCLUDED.area_sqm, parcels.area_sqm),
    official_price_sqm = COALESCE(EXCLUDED.official_price_sqm, parcels.official_price_sqm),
    road_access = COALESCE(EXCLUDED.road_access, parcels.road_access),
    terrain_height = COALESCE(EXCLUDED.terrain_height, parcels.terrain_height),
    terrain_shape = COALESCE(EXCLUDED.terrain_shape, parcels.terrain_shape),
    elevation_m = COALESCE(EXCLUDED.elevation_m, parcels.elevation_m),
    slope_grade = COALESCE(EXCLUDED.slope_grade, parcels.slope_grade),
    requires_farmland_cert = EXCLUDED.requires_farmland_cert,
    lat = COALESCE(EXCLUDED.lat, parcels.lat),
    lng = COALESCE(EXCLUDED.lng, parcels.lng),
    synced_at = NOW(),
    updated_at = NOW();
"""
    )

    if lp_by_year:
        lp_vals = ", ".join(f"({sql_literal(codes.pnu)}, {yr}, {pr})" for yr, pr in sorted(lp_by_year.items()))
        sql_parts.append(
            f"""
INSERT INTO land_price_history (pnu, base_year, official_price_sqm)
VALUES {lp_vals}
ON CONFLICT (pnu, base_year) DO UPDATE SET official_price_sqm = EXCLUDED.official_price_sqm;
"""
        )

    if reg_set:
        sql_parts.append(f"DELETE FROM parcel_regulations WHERE pnu = {sql_literal(codes.pnu)};")
        reg_vals = ", ".join(
            f"({sql_literal(codes.pnu)}, {sql_literal(cat)}, {sql_literal(rn)}, {sql_literal(gr)})"
            for (cat, rn), gr in sorted(reg_set.items())
        )
        sql_parts.append(
            f"INSERT INTO parcel_regulations (pnu, law_category, regulation_name, grade_code) VALUES {reg_vals};"
        )

    if bld_rows:
        sql_parts.append(f"DELETE FROM building_ledgers WHERE pnu = {sql_literal(codes.pnu)};")
        bld_vals = ",\n    ".join(
            f"({sql_literal(pk)}, {sql_literal(pnu)}, {sql_literal(lt)}, {sql_literal(bn)}, {sql_literal(dn)}, "
            f"{sql_literal(mp)}, {sql_literal(pa)}, {sql_literal(aa)}, {sql_literal(ta)}, {sql_literal(va)}, "
            f"{sql_literal(bcr)}, {sql_literal(far)}, {sql_literal(st)}, {gf}, {uf}, {sql_literal(ht)}, "
            f"{hh}, {dc}, {sql_literal(ua)}, {pk_cnt}, NOW())"
            for pk, pnu, lt, bn, dn, mp, pa, aa, ta, va, bcr, far, st, gf, uf, ht, hh, dc, ua, pk_cnt in bld_rows
        )
        sql_parts.append(
            f"""
INSERT INTO building_ledgers (
    mgm_bldrgst_pk, pnu, ledger_type, building_name, dong_name, main_purpose,
    plat_area_sqm, arch_area_sqm, tot_area_sqm, vl_rat_estm_tot_area_sqm,
    cur_bcr_pct, cur_far_pct, main_structure, grnd_flr_cnt, ugrnd_flr_cnt,
    height_m, hhld_cnt, dong_cnt, use_apr_date, total_parking_cnt, synced_at
) VALUES
    {bld_vals};
"""
        )

    if flr_rows:
        flr_vals = ", ".join(
            f"({sql_literal(pk)}, {sql_literal(fn)}, {sql_literal(mp)}, {sql_literal(fa)})"
            for pk, fn, mp, fa in flr_rows
        )
        sql_parts.append(
            f"INSERT INTO building_floors (mgm_bldrgst_pk, flr_no_name, main_purpose, flr_area_sqm) VALUES {flr_vals};"
        )

    sql_parts.append(
        f"""
INSERT INTO ai_parcel_briefings (pnu, line1_legal_profit, line2_bcr_zoning, line3_env_risk, updated_at)
VALUES ({sql_literal(codes.pnu)}, {sql_literal(line1)}, {sql_literal(line2)}, {sql_literal(line3)}, NOW())
ON CONFLICT (pnu) DO UPDATE SET
    line1_legal_profit = EXCLUDED.line1_legal_profit,
    line2_bcr_zoning = EXCLUDED.line2_bcr_zoning,
    line3_env_risk = EXCLUDED.line3_env_risk,
    updated_at = NOW();

-- 비마스킹 실거래 내역이 동일 법정동+지번으로 존재하면 PNU 자동 연결
UPDATE real_transactions
SET pnu = {sql_literal(codes.pnu)}
WHERE bjd_code = {sql_literal(codes.bjd_code)}
  AND jibun_raw = {sql_literal(codes.rtms_jibun)}
  AND pnu IS NULL;

COMMIT;
"""
    )

    run_sql("\n".join(sql_parts), env)
    return {
        "ok": True,
        "query": query,
        "pnu": codes.pnu,
        "is_mountain": codes.is_mountain,
        "jibun": jibun_full,
        "jimok": jimok,
        "area_sqm": area_sqm,
        "zone": zone_name_1,
        "buildings": len(bld_rows),
        "floors": len(flr_rows),
        "regulations": len(reg_set),
        "price_years": len(lp_by_year),
        "bcr": primary_bld[10] if primary_bld else 0.0,
    }


def main() -> None:
    env = load_env()
    queries = sys.argv[1:] if len(sys.argv) > 1 else DEFAULT_WARMUP_QUERIES
    print(f"총 {len(queries)}개 제주 필지 공적장부(브이월드·건축HUB·표고) 조회 및 DB 캐싱 시작...")
    for q in queries:
        res = ingest_parcel_by_address(q, env)
        if res.get("ok"):
            view_mode = f"건축물 {res['buildings']}동(건폐율 {res['bcr']}%)" if res["buildings"] > 0 else "토지(나대지·임야) 전용 뷰"
            print(
                f" [완료] {q} -> PNU={res['pnu']} ({res['jibun']}) | 지목={res['jimok']} | "
                f"{res['zone']} | 규제={res['regulations']}건 | 공시지가이력={res['price_years']}년 | {view_mode}"
            )
        else:
            print(f" [실패] {q} -> {res.get('error')}")


if __name__ == "__main__":
    main()
