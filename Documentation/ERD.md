# 제주 AI 부동산 시세·입지 분석 대시보드 — 데이터베이스 설계 및 ERD

- **기준 UI**: 1단계 메인 검색화면 + 2단계 상세 조회화면 **1안(2열 집중형)** 최종 확정 HTML 프로토타입 1:1 대조 완료
- **대상 DBMS**: PostgreSQL 18 (`estate` DB, `snake_case` 네이밍 컨벤션 준수)
- **공간/검색 확장 (별도 설치 불필요, 기본 내장)**: `cube`, `earthdistance` (반경 거리 계산·인덱스), `pg_trgm` (주소·건물명 빠른 부분 검색), `pgcrypto` (UUID 생성)
- **작성일**: 2026-12-11

---

## 1. ERD 설계 핵심 원칙 4가지

1. **중심 키(Primary Key)는 19자리 `pnu`(필지고유번호)로 통일**
   - 제주는 임야(`산 59-8` 등) 거래 비중이 높아 문자열 지번 조인 시 오류가 잦습니다.
   - `법정동코드(10자리) + 대지구분(1자리: 일반 '1', 산 '2') + 본번(4자리) + 부번(4자리)` 조합의 **19자리 `pnu`**를 중심 키로 사용합니다.
   - 순수 임야·나대지는 건물이 없으므로 `parcels (1) : building_ledgers (0..N)` **Optional 관계**로 설계하여 `building_ledgers`가 `0건`이어도 에러 없이 토지 전용 뷰로 정상 출력됩니다.

2. **현재 PostgreSQL 18 환경에 맞춘 공간 거리 계산 (`cube` + `earthdistance`)**
   - 현재 중앙 PostgreSQL 18 서버에는 `PostGIS`가 설치되어 있지 않으므로, **별도 설치 없이 기본 내장된 `cube` + `earthdistance` 확장**을 사용합니다.
   - `parcels(lat, lng)`와 `env_hazard_facilities(lat, lng)`에 `ll_to_earth(lat, lng)` 기반 GiST 인덱스를 걸어 **인근 유사거래 반경 검색(`100m → 200m → 500m → 최대 1km`)**과 **반경 1km 환경유해시설 거리 계산**을 밀리초 단위로 처리합니다. *(추후 지적도 폴리곤 연산이 필요해지면 PostGIS `geometry` 컬럼만 추가 확장 가능)*

3. **건축물대장 총괄표제부(`RECAP`) · 표제부(`TITLE`) 구분 및 API 캐싱**
   - 실데이터 검증 결과, 아파트·다동 집합건축물은 개별 동 표제부(`getBrTitleInfo`)에서 `platArea=0`, `bcRat=0`으로 내려오고 **총괄표제부(`getBrRecapTitleInfo`)**에 단지 전체 건폐율·용적률이 존재합니다.
   - `building_ledgers.ledger_type` (`'RECAP'` / `'TITLE'`)으로 구분 저장하고, 공공데이터포털 간헐적 `503` 장애 대응을 위해 주요 외부 API 테이블에 `synced_at` 캐시 갱신 시각을 둡니다.

4. **공공 API 원본과 AI 생성 캐시 분리**
   - 좌측 하단 `AI 입지·법규 핵심 요점(3줄)`은 매 조회마다 LLM을 호출하지 않고 `ai_parcel_briefings` 테이블에 필지별 캐싱해 두고, 원천 데이터가 갱신될 때만 재생성합니다.

---

## 2. 주소 파싱 및 외부 API 대지구분 코드 매핑 규칙 (필수 준수)

| 구분 | 일반 대지 (예: `내도동 333-9`) | 산 / 임야 (예: `애월읍 봉성리 산 59-8`) | 비고 |
|---|---|---|---|
| **판별 기준** | `mountain_yn = 'N'` | 카카오 `address.mountain_yn = 'Y'` 또는 지번이 `'산'`/`'임'` 시작 | 카카오 일반 지번 0건 시 `'산 '` 붙여 1회 자동 재검색 |
| **본번(`bun`) / 부번(`ji`)** | `'0333'` / `'0009'` | `'0059'` / `'0008'` | `'산'`/`'임'`·공백 제거 후 4자리 `zfill(4)` (부번 없으면 `'0000'`) |
| **19자리 `pnu` (DB PK · 브이월드)** | 대지구분 **`'1'`** | 대지구분 **`'2'`** | `법정동(10) + '1'/'2' + bun(4) + ji(4)` |
| **국토부 건축물대장 `platGbCd`** | **`'0'`** | **`'1'`** | PNU의 `1/2`와 다르므로 주의 |
| **국토부 실거래가 지번(`jibun_raw`)** | `'333-9'` | `'산59-8'` | 마스킹(`123*`) 시 `pnu = NULL` 허용 후 집계 활용 |

---

## 3. 화면 UI 컴포넌트 ↔ 테이블 매핑표 (1안 확정본 기준)

| 화면 위치 | 확정 UI 요소 | 매핑 테이블명 | 비고 |
|---|---|---|---|
| **1단계 첫 화면** | 주소·건물명·`'산'` 필지 통합 검색창 | `parcels`, `building_ledgers` | `pg_trgm` 인덱스 기반 지번·도로명·건물명 검색 |
| **1단계 위젯/모달** | 월간 최다 거래 지역 & 유형별 평균 시세 추이 | `region_monthly_stats` | `real_transactions` 월별 배치 집계 테이블 |
| **2단계 상단 헤더** | 타이틀 옆 **동네 이슈 롤링 티커** *(2단계 전용)* | `local_issues`, `bjd_regions` | 조회 필지의 `bjd_code`(읍·면·동) 기준 매칭 |
| **1안 좌측 ①** | 토지표시(지목·면적·표고/경사·학군) · 공시지가/공동주택가격 · 농취증 배지 | `parcels`, `land_price_history` | 지목(`전·답·과수원`) 기반 농취증 판별, 임야는 표고·경사 노출 |
| **1안 좌측 ②** | 국토계획법 · 제주 보전등급 · **조례 게이지바** | `parcel_regulations`, `jeju_ordinance_limits` | 용도지역별 제주 조례 건폐율·용적률 상한 조인 |
| **1안 좌측 ③** | 건축물대장 표제부 · 층별현황 · 위반건축물 배지(등재일 포함) | `building_ledgers`, `building_floors` | 임야/나대지는 `0건` → 토지 전용 뷰 분기 |
| **1안 좌측 하단** | 환경·법적 경고 배지 + **AI 입지·법규 요점(3줄)** | `env_hazard_facilities`, `ai_parcel_briefings` (+ `building_ledgers`, `parcels`, `parcel_regulations`) | 환경시설은 1km `earthdistance` 검색, 위반·농지·보전 경고는 공적장부에서 자동 조합 |
| **1안 우측 상단** | 실거래가 · 평당가 · 수익률 · **24개월 추이 그래프** | `real_transactions` | 매매·전월세 실거래 시계열 (`is_canceled = false`) |
| **1안 우측 하단** | **카카오맵 유사거래 핀 (Hover 툴팁 & 클릭 스펙표)** | `real_transactions` + `parcels` + `building_ledgers` | 반경 `100m → 200m → 500m → 1km` 단계 확대 |
| **우측 하단 플로팅** | **AI 중개 어시스턴트 채팅창** | `ai_chat_sessions`, `ai_chat_messages` | 필지 컨텍스트(`pnu`) 기반 중개사 질의응답 로그 |

---

## 4. 전체 ERD 구조도 (Mermaid)

```mermaid
erDiagram
    bjd_regions ||--o{ parcels : "법정동 포함 (1:N)"
    bjd_regions ||--o{ local_issues : "동네 이슈 롤링 (1:N)"
    bjd_regions ||--o{ region_monthly_stats : "지역·유형별 월간통계 (1:N)"
    bjd_regions ||--o{ real_transactions : "법정동 실거래 집계 (1:N)"

    jeju_ordinance_limits ||--o{ parcels : "용도지역 조례상한 기준 (1:N)"
    parcels ||--o{ land_price_history : "연도별 공시지가 (1:N)"
    parcels ||--o{ parcel_regulations : "지역·지구·보전등급 (1:N)"

    parcels ||--o{ building_ledgers : "필지 내 건축물 (1:0..N)"
    building_ledgers ||--o{ building_floors : "층별현황 (1:N)"

    parcels |o--o{ real_transactions : "필지 실거래 매칭 (0..1:N)"
    building_ledgers |o--o{ real_transactions : "건물 실거래 매칭 (0..1:N)"

    parcels ||--o| ai_parcel_briefings : "AI 핵심요점 캐시 (1:0..1)"
    parcels ||--o{ ai_chat_sessions : "플로팅 챗봇 세션 (1:N)"
    ai_chat_sessions ||--o{ ai_chat_messages : "질의응답 메시지 (1:N)"

    bjd_regions {
        varchar(10) bjd_code PK "법정동코드 10자리 (예: 5011014000)"
        varchar(20) sido_name "제주특별자치도"
        varchar(20) sigungu_name "제주시 / 서귀포시"
        varchar(30) eup_myeon_dong "읍·면·동명 (이슈 티커 표시용)"
    }

    jeju_ordinance_limits {
        varchar(30) ordinance_zone_code PK "용도지역·취락지구 코드"
        varchar(50) zone_name "용도지역명 (제1종일반주거, 보전관리 등)"
        numeric max_bcr_pct "제주 조례 건폐율 상한 (%)"
        numeric max_far_pct "제주 조례 용적률 상한 (%)"
    }

    parcels {
        varchar(19) pnu PK "19자리 필지고유번호"
        varchar(10) bjd_code FK "법정동코드"
        varchar(30) ordinance_zone_code FK "대표 용도지역 코드"
        boolean is_mountain "산 필지 여부 (true: 산)"
        varchar(4) bun "본번 4자리 zero-fill"
        varchar(4) ji "부번 4자리 zero-fill"
        varchar(20) jibun_text "지번 표기 (예: 산 59-8)"
        varchar(200) road_address "도로명 주소"
        varchar(20) jimok "지목 (대, 전, 임야 등)"
        numeric area_sqm "토지면적 (㎡)"
        bigint official_price_sqm "최신 개별공시지가 (원/㎡)"
        varchar(50) road_access "도로접면 (중로한면, 세로가, 맹지 등)"
        varchar(30) terrain_height "지형높이 (평지, 완경사 등)"
        varchar(30) terrain_shape "지형형상 (정방형, 세장형 등)"
        numeric elevation_m "표고 (m, 임야·중산간 필지용)"
        varchar(30) slope_grade "경사도 (예: 완경사 5~10도)"
        varchar(100) school_district "배정 학군 (공동주택용, 예: 한라초·한라중)"
        boolean requires_farmland_cert "농취증 필수 여부 (전/답/과수원)"
        double lat "위도 (카카오맵 및 earthdistance 검색용)"
        double lng "경도 (카카오맵 및 earthdistance 검색용)"
        timestamp synced_at "외부 API 최종 동기화 일시"
    }

    land_price_history {
        bigserial price_id PK "공시지가 이력 PK"
        varchar(19) pnu FK "필지 PNU"
        int base_year "기준 연도 (예: 2026)"
        bigint official_price_sqm "개별공시지가 (원/㎡)"
    }

    parcel_regulations {
        bigserial reg_id PK "규제 내역 PK"
        varchar(19) pnu FK "필지 PNU"
        varchar(20) law_category "국토계획법 / 제주특별법 / 기타법령"
        varchar(80) regulation_name "보전관리지역, 지하수보전3등급 등"
        varchar(20) grade_code "보전지구 등급 (1~5등급 등)"
    }

    building_ledgers {
        varchar(33) mgm_bldrgst_pk PK "건축물대장 관리번호"
        varchar(19) pnu FK "소속 필지 PNU"
        varchar(10) ledger_type "RECAP(총괄표제부) / TITLE(표제부)"
        varchar(100) building_name "건물명 (툴팁·비교표 노출명)"
        varchar(40) dong_name "동명 (주건축물제1동, 101동 등)"
        varchar(60) main_purpose "주용도 (제2종근린생활, 공동주택 등)"
        numeric plat_area_sqm "대지면적 (㎡)"
        numeric arch_area_sqm "건축면적 (㎡)"
        numeric tot_area_sqm "연면적 (㎡)"
        numeric vl_rat_estm_tot_area_sqm "용적률산정연면적 (㎡)"
        numeric cur_bcr_pct "현재 건폐율 (%, bcRat)"
        numeric cur_far_pct "현재 용적률 (%, vlRat)"
        varchar(50) main_structure "주구조 (철근콘크리트 등)"
        int grnd_flr_cnt "지상층수"
        int ugrnd_flr_cnt "지하층수"
        numeric height_m "건축물 높이 (m)"
        int hhld_cnt "세대수"
        int dong_cnt "총 동수 (공동주택 단지용)"
        date use_apr_date "사용승인일 (준공일자)"
        int total_parking_cnt "총 주차대수"
        varchar(30) direction "주출입구/거실 방향"
        bigint official_apt_price "공동주택 공시가격 (원, 아파트용)"
        int avg_mgmt_fee_manwon "월평균 관리비 (만원, 아파트 선택)"
        boolean is_violation "위반건축물 등재 여부"
        date violation_reg_date "위반건축물 등재일자"
        varchar(200) violation_summary "위반 요약 (일사편리 원문 확인 안내)"
        timestamp synced_at "국토부 API 최종 동기화 일시"
    }

    building_floors {
        bigserial floor_id PK "층별현황 PK"
        varchar(33) mgm_bldrgst_pk FK "건축물대장 PK"
        varchar(20) flr_no_name "층명 (지하1층, 1층, 2층 등)"
        varchar(60) main_purpose "층별 용도 (소매점, 의원, 주택 등)"
        numeric flr_area_sqm "층별 면적 (㎡)"
    }

    real_transactions {
        bigserial tx_id PK "실거래 PK"
        varchar(19) pnu FK "매칭된 필지 PNU (지번 마스킹 시 NULL)"
        varchar(33) mgm_bldrgst_pk FK "매칭된 건물 PK (토지거래는 NULL)"
        varchar(10) bjd_code FK "법정동코드"
        varchar(30) jibun_raw "원본 지번 (123-4, 산59-8, 123* 등)"
        varchar(20) property_type "APT / VILLA / HOUSE / COMMERCIAL / LAND"
        varchar(10) deal_type "SALE(매매) / JEONSE(전세) / WOLSE(월세)"
        date contract_date "계약일자 (24개월 차트·툴팁용)"
        bigint deal_amount_manwon "매매가 또는 보증금 (만원)"
        int monthly_rent_manwon "월세 (만원, 매매/전세는 0)"
        numeric exclusive_or_land_area "전용면적 또는 거래토지면적 (㎡)"
        int deal_floor "거래 층수"
        bigint pyeong_price_manwon "평당 환산 단가 (만원)"
        boolean is_canceled "해제여부 (해제건 통계 제외)"
    }

    env_hazard_facilities {
        bigserial facility_id PK "환경유해시설 PK"
        varchar(30) hazard_type "PIG_FARM(양돈) / WASTEWATER / AIR_EMISSION"
        varchar(100) facility_name "시설명"
        varchar(20) risk_level "치명 / 경고 / 주의 / 확인필요"
        double lat "위도 (earthdistance 반경 1km 검색용)"
        double lng "경도 (earthdistance 반경 1km 검색용)"
    }

    local_issues {
        bigserial issue_id PK "동네 이슈 PK"
        varchar(10) bjd_code FK "읍·면·동 매핑 코드"
        varchar(150) headline "타이틀 옆 롤링 한줄 이슈 텍스트"
        varchar(300) source_url "제주도청 고시·보도자료 원문 URL"
        date published_date "게시일"
        boolean is_active "롤링 노출 여부"
    }

    region_monthly_stats {
        bigserial stat_id PK "월간 집계 PK"
        varchar(6) stat_yyyymm "집계년월 (예: 202612)"
        varchar(10) bjd_code FK "읍·면·동 코드 (전체 평균은 ALL)"
        varchar(20) property_type "APT / LAND / VILLA / COMMERCIAL / ALL"
        int deal_count "월간 거래건수 (첫화면 최다거래 지역용)"
        bigint avg_deal_manwon "평균 거래금액 또는 평당가 (만원)"
    }

    ai_parcel_briefings {
        varchar(19) pnu PK,FK "필지 PNU"
        text line1_legal_profit "1줄: 적법·수익 또는 전세가율 요점"
        text line2_bcr_zoning "2줄: 건축 여력 또는 보전지구 요점"
        text line3_env_risk "3줄: 환경 유의 또는 리스크 주의 요점"
        numeric est_yield_pct "추정 임대수익률 또는 전세가율 (%)"
        timestamp updated_at "마지막 AI 분석 일시"
    }

    ai_chat_sessions {
        uuid session_id PK "채팅 세션 UUID"
        varchar(19) pnu FK "질문 대상 필지 PNU"
        timestamp created_at "세션 생성 일시"
    }

    ai_chat_messages {
        bigserial msg_id PK "채팅 메시지 PK"
        uuid session_id FK "채팅 세션 UUID"
        varchar(10) role "USER / ASSISTANT"
        text content "질문 및 답변 본문"
        timestamp created_at "메시지 생성 일시"
    }
```

---

## 5. PostgreSQL 18 (`cube` + `earthdistance`) 핵심 조회 패턴

### ① 확장 및 공간 인덱스 설정 (테이블 생성 시 1회 실행)
```sql
CREATE EXTENSION IF NOT EXISTS cube;
CREATE EXTENSION IF NOT EXISTS earthdistance;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 반경 거리 검색용 GiST 인덱스 (PostGIS 없이 고속 반경 조회)
CREATE INDEX idx_parcels_earth
  ON parcels USING gist (ll_to_earth(lat, lng));

CREATE INDEX idx_env_hazard_earth
  ON env_hazard_facilities USING gist (ll_to_earth(lat, lng));
```

### ② 카카오맵 인근 유사거래 핀 조회 (`100m → 200m → 500m → 최대 1km`)
- 백엔드(FastAPI)에서 `radius_m`을 `[100, 200, 500, 1000]` 순으로 조회하다가 결과 건수가 기준(예: 3건 이상 또는 1건 이상)에 도달하면 즉시 반환합니다.
```sql
SELECT
    p.pnu,
    COALESCE(b.building_name, p.jibun_text) AS display_name,
    ROUND(earth_distance(ll_to_earth(:base_lat, :base_lng), ll_to_earth(p.lat, p.lng))) AS distance_m,
    t.deal_amount_manwon,
    t.exclusive_or_land_area,
    b.use_apr_date,
    t.contract_date,
    p.lat,
    p.lng
FROM parcels p
JOIN real_transactions t ON t.pnu = p.pnu AND t.is_canceled = false
LEFT JOIN LATERAL (
    SELECT building_name, use_apr_date
    FROM building_ledgers bl
    WHERE bl.pnu = p.pnu
    ORDER BY (bl.ledger_type = 'RECAP') DESC, bl.tot_area_sqm DESC NULLS LAST
    LIMIT 1
) b ON true
WHERE p.pnu <> :base_pnu
  AND earth_box(ll_to_earth(:base_lat, :base_lng), :radius_m) @> ll_to_earth(p.lat, p.lng)
  AND earth_distance(ll_to_earth(:base_lat, :base_lng), ll_to_earth(p.lat, p.lng)) <= :radius_m
ORDER BY distance_m ASC, t.contract_date DESC
LIMIT 20;
```

### ③ 건폐율·용적률 조례 비교 게이지바 (총괄표제부 우선 + 구건물 보정)
- 아파트·다동 단지는 `ledger_type = 'RECAP'`(총괄표제부) 행을 우선 사용하고, 일반건축물은 `TITLE`(표제부) 행을 사용합니다.
- `cur_bcr_pct = 0`이더라도 `plat_area_sqm > 0 AND arch_area_sqm > 0`이면 `ROUND(arch_area_sqm / plat_area_sqm * 100, 2)`로 보정합니다.
- 건물이 없는 나대지·임야(`building_ledgers` 0건)는 현재 건폐율 `0%`로 내려 *"나대지(0%) / 조례 상한 20%"* 형태로 표시합니다.

### ④ 반경 1km 환경유해시설 경고 조회
```sql
SELECT
    facility_id,
    hazard_type,
    facility_name,
    risk_level,
    ROUND(earth_distance(ll_to_earth(:base_lat, :base_lng), ll_to_earth(lat, lng))) AS distance_m
FROM env_hazard_facilities
WHERE earth_box(ll_to_earth(:base_lat, :base_lng), 1000) @> ll_to_earth(lat, lng)
  AND earth_distance(ll_to_earth(:base_lat, :base_lng), ll_to_earth(lat, lng)) <= 1000
ORDER BY distance_m ASC;
```

### ⑤ 국토부 실거래가 지번 마스킹(`123*`) 매칭 처리
- 아파트·연립다세대: `(bjd_code + 본번/부번 또는 단지명)`으로 `pnu` 매칭 저장
- 지번 마스킹된 단독·상가 거래: `jibun_raw`에 원문 보존, 후보 매핑 불가 시 `pnu = NULL`로 저장하되 `bjd_code` 기반 24개월 지역 시세 추이 및 `region_monthly_stats` 집계에 포함

---

## 6. [부록] dbdiagram.io 시각화용 DBML 코드

[dbdiagram.io](https://dbdiagram.io/d)에 아래 코드를 그대로 붙여넣으면 발표자료·기획서용 ERD 이미지를 즉시 생성할 수 있습니다.

```dbml
Table bjd_regions {
  bjd_code varchar(10) [pk, note: '법정동코드 10자리']
  sido_name varchar(20)
  sigungu_name varchar(20)
  eup_myeon_dong varchar(30) [note: '동네 이슈 롤링 티커 표시명']
}

Table jeju_ordinance_limits {
  ordinance_zone_code varchar(30) [pk]
  zone_name varchar(50) [note: '용도지역명']
  max_bcr_pct numeric [note: '제주 조례 건폐율 상한(%)']
  max_far_pct numeric [note: '제주 조례 용적률 상한(%)']
}

Table parcels {
  pnu varchar(19) [pk, note: '19자리 필지고유번호 (일반:1, 산:2)']
  bjd_code varchar(10) [ref: > bjd_regions.bjd_code]
  ordinance_zone_code varchar(30) [ref: > jeju_ordinance_limits.ordinance_zone_code]
  is_mountain boolean [note: '산 필지 여부']
  bun varchar(4) [note: '본번 4자리 zero-fill']
  ji varchar(4) [note: '부번 4자리 zero-fill']
  jibun_text varchar(20)
  road_address varchar(200)
  jimok varchar(20)
  area_sqm numeric
  official_price_sqm bigint [note: '최신 개별공시지가(원/㎡)']
  road_access varchar(50)
  terrain_height varchar(30)
  terrain_shape varchar(30)
  elevation_m numeric [note: '표고(m, 임야용)']
  slope_grade varchar(30) [note: '경사도(임야용)']
  school_district varchar(100) [note: '배정 학군(아파트용)']
  requires_farmland_cert boolean [note: '농취증 필요 여부']
  lat double [note: 'earthdistance 반경검색용 위도']
  lng double [note: 'earthdistance 반경검색용 경도']
  synced_at timestamp [note: '외부 API 동기화 시각']
}

Table land_price_history {
  price_id bigserial [pk]
  pnu varchar(19) [ref: > parcels.pnu]
  base_year int
  official_price_sqm bigint
}

Table parcel_regulations {
  reg_id bigserial [pk]
  pnu varchar(19) [ref: > parcels.pnu]
  law_category varchar(20) [note: '국토계획법 / 제주특별법 / 기타법령']
  regulation_name varchar(80) [note: '지하수3등급, 경관3등급 등']
  grade_code varchar(20)
}

Table building_ledgers {
  mgm_bldrgst_pk varchar(33) [pk, note: '건축물대장 PK']
  pnu varchar(19) [ref: > parcels.pnu]
  ledger_type varchar(10) [note: 'RECAP(총괄표제부) / TITLE(표제부)']
  building_name varchar(100)
  dong_name varchar(40)
  main_purpose varchar(60)
  plat_area_sqm numeric
  arch_area_sqm numeric
  tot_area_sqm numeric
  vl_rat_estm_tot_area_sqm numeric
  cur_bcr_pct numeric [note: 'bcRat 건폐율(%)']
  cur_far_pct numeric [note: 'vlRat 용적률(%)']
  main_structure varchar(50)
  grnd_flr_cnt int
  ugrnd_flr_cnt int
  height_m numeric
  hhld_cnt int
  dong_cnt int [note: '총 동수(단지용)']
  use_apr_date date [note: '사용승인일(준공일)']
  total_parking_cnt int
  direction varchar(30)
  official_apt_price bigint [note: '공동주택 공시가격(원)']
  avg_mgmt_fee_manwon int [note: '월평균 관리비(만원)']
  is_violation boolean [note: '위반건축물 여부']
  violation_reg_date date [note: '위반건축물 등재일자']
  violation_summary varchar(200)
  synced_at timestamp [note: '국토부 API 동기화 시각']
}

Table building_floors {
  floor_id bigserial [pk]
  mgm_bldrgst_pk varchar(33) [ref: > building_ledgers.mgm_bldrgst_pk]
  flr_no_name varchar(20)
  main_purpose varchar(60)
  flr_area_sqm numeric
}

Table real_transactions {
  tx_id bigserial [pk]
  pnu varchar(19) [ref: > parcels.pnu, null]
  mgm_bldrgst_pk varchar(33) [ref: > building_ledgers.mgm_bldrgst_pk, null]
  bjd_code varchar(10) [ref: > bjd_regions.bjd_code]
  jibun_raw varchar(30) [note: '123-4 / 산59-8 / 123*']
  property_type varchar(20)
  deal_type varchar(10)
  contract_date date
  deal_amount_manwon bigint
  monthly_rent_manwon int
  exclusive_or_land_area numeric
  deal_floor int
  pyeong_price_manwon bigint
  is_canceled boolean
}

Table env_hazard_facilities {
  facility_id bigserial [pk]
  hazard_type varchar(30) [note: 'PIG_FARM / WASTEWATER / AIR_EMISSION']
  facility_name varchar(100)
  risk_level varchar(20)
  lat double
  lng double
}

Table local_issues {
  issue_id bigserial [pk]
  bjd_code varchar(10) [ref: > bjd_regions.bjd_code]
  headline varchar(150) [note: '상단 타이틀 옆 롤링 문구']
  source_url varchar(300)
  published_date date
  is_active boolean
}

Table region_monthly_stats {
  stat_id bigserial [pk]
  stat_yyyymm varchar(6)
  bjd_code varchar(10) [ref: > bjd_regions.bjd_code]
  property_type varchar(20)
  deal_count int
  avg_deal_manwon bigint
}

Table ai_parcel_briefings {
  pnu varchar(19) [pk, ref: - parcels.pnu]
  line1_legal_profit text
  line2_bcr_zoning text
  line3_env_risk text
  est_yield_pct numeric
  updated_at timestamp
}

Table ai_chat_sessions {
  session_id uuid [pk]
  pnu varchar(19) [ref: > parcels.pnu]
  created_at timestamp
}

Table ai_chat_messages {
  msg_id bigserial [pk]
  session_id uuid [ref: > ai_chat_sessions.session_id]
  role varchar(10)
  content text
  created_at timestamp
}
```
