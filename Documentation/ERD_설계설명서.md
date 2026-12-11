# 제주 AI 부동산 대시보드 — ERD 구조 및 설계 설명서

- **연관 문서**: `Documentation/ERD.md` (상세 컬럼 명세 · Mermaid ERD · DBML 코드)
- **작성일**: 2026-12-11
- **목적**: 팀원 간 DB 구조 공유, 역할 분담 및 과제 평가·발표 시 테이블 설계 근거 설명용

---

## 1. 전체 구조 한 줄 요약

총 **14개 테이블**이 **`parcels`(토지 필지, PK: 19자리 `pnu`)를 중심 허브**로 연결된 구조이며, 역할에 따라 **5개 그룹**으로 나뉩니다.

```mermaid
flowchart TD
    subgraph G1["1. 기준 코드 사전 (2개)"]
        BJD["bjd_regions (법정동 코드)"]
        ORD["jeju_ordinance_limits (제주 조례 상한)"]
    end

    subgraph G2["2. 토지 · 규제 그룹 (3개)"]
        PAR["parcels (중심 허브: 19자리 PNU)"]
        LPH["land_price_history (공시지가 이력)"]
        REG["parcel_regulations (지역·지구·보전등급)"]
    end

    subgraph G3["3. 건축물 그룹 (2개, 임야/나대지는 0건)"]
        BLD["building_ledgers (표제부·총괄표제부)"]
        FLR["building_floors (층별현황)"]
    end

    subgraph G4["4. 실거래 · 통계 · 주변환경 그룹 (4개)"]
        TX["real_transactions (실거래 내역)"]
        STAT["region_monthly_stats (월간 지역·유형 통계)"]
        ISS["local_issues (동네 이슈 롤링)"]
        HAZ["env_hazard_facilities (양돈·배출시설 1km 공간검색)"]
    end

    subgraph G5["5. AI 브리핑 · 챗봇 그룹 (3개)"]
        BRF["ai_parcel_briefings (AI 3줄 핵심요점 캐시)"]
        SES["ai_chat_sessions (챗봇 세션)"]
        MSG["ai_chat_messages (챗봇 메시지)"]
    end

    BJD --> PAR
    BJD --> TX
    BJD --> STAT
    BJD --> ISS
    ORD --> PAR
    PAR --> LPH
    PAR --> REG
    PAR -. "1 : 0..N (건물 없을 수 있음)" .-> BLD
    BLD --> FLR
    PAR -. "0..1 : N (지번 마스킹 대응)" .-> TX
    BLD -. "0..1 : N (토지거래는 건물 없음)" .-> TX
    PAR -. "반경 1km 거리계산 (earthdistance)" .- HAZ
    PAR --> BRF
    PAR --> SES
    SES --> MSG
```

---

## 2. 왜 건물이 아니라 `parcels`(토지)가 중심인가요?

- 제주 부동산은 타 시도와 달리 **건물이 없는 땅(중산간 임야 `'산 59-8'`, 개발용 나대지, 전·답)** 거래 비중이 매우 높습니다.
- 만약 건물 테이블을 중심에 두면 건축물대장이 `0건`인 임야·나대지를 조회할 수 없습니다.
- 따라서 모든 부동산의 물리적 최소 단위인 **토지 필지(`parcels`)를 중심(`1`)**에 두고, 건축물(`building_ledgers`)은 **"있을 수도 있고 없을 수도 있는(`0..N`)" Optional 관계**로 설계해 건물 유무와 무관하게 단일 구조로 동작하도록 했습니다.

---

## 3. 5개 그룹별 테이블 상세 설명 (총 14개)

### 그룹 ① 기준 코드 사전 (2개 — 공통 마스터 테이블)
1. **`bjd_regions` (법정동 코드 마스터)**
   - 제주시·서귀포시 산하 읍·면·동(`5011014000` 등 10자리 법정동 코드) 사전입니다.
   - 필지(`parcels`), 실거래(`real_transactions`), 월간 통계(`region_monthly_stats`), 동네 이슈(`local_issues`)를 지역 단위로 묶어주는 기준점입니다.
2. **`jeju_ordinance_limits` (제주 도시계획조례 상한 기준)**
   - 용도지역별(`제1종일반주거지역`, `보전관리지역`, `계획관리지역`, `자연취락지구` 등) 제주특별자치도 조례상 **건폐율·용적률 최대 한도(%)**를 저장합니다.
   - 상세 화면 좌측 ②번 카드의 **건폐율·용적률 조례 비교 게이지바** 상한선 기준값으로 조인됩니다.

---

### 그룹 ② 토지 · 규제 그룹 (3개 — 상세 화면 좌측 ①·②번 영역)
3. **`parcels` (필지·토지 마스터 — 전체 ERD의 중심 허브)**
   - **PK**: 19자리 `pnu` (`법정동 10자리 + 대지구분 1자리[일반:1, 산:2] + 본번 4자리 + 부번 4자리`)
   - 지번·도로명 주소, 지목(`대`, `전`, `임야`), 면적, 최신 개별공시지가, 도로접면(`중로한면`, `맹지` 등), 지형·형상, 임야용 표고·경사도(`elevation_m`, `slope_grade`), 아파트용 배정 학군(`school_district`), 농취증 필요 여부(`requires_farmland_cert`), 위·경도(`lat`, `lng`)를 담습니다.
4. **`land_price_history` (연도별 개별공시지가 이력, `1 : N`)**
   - 한 필지의 연도별 공시지가 변동 추이를 관리하기 위해 이력 테이블로 정규화 분리했습니다.
5. **`parcel_regulations` (필지별 지역·지구·제주 보전등급, `1 : N`)**
   - 한 필지에는 국토계획법(`보전관리지역`)과 제주특별법(`지하수보전 3등급`, `경관보전 3등급`, `생태계 4-2등급`) 등 **여러 규제가 동시에 지정**되므로 `1 : N` 테이블로 분리해 유연하게 저장합니다.

---

### 그룹 ③ 건축물 그룹 (2개 — 상세 화면 좌측 ③번 영역)
6. **`building_ledgers` (건축물대장 표제부 · 총괄표제부, `1 : 0..N`)**
   - 국토부 건축HUB API 데이터를 저장하며, 나대지·임야인 경우 해당 `pnu`에 행이 `0건`이 되어 프론트엔드에서 자동으로 건축물 카드가 숨겨집니다.
   - **`ledger_type` (`RECAP` / `TITLE`)**: 아파트·다동 단지는 개별 동 표제부(`TITLE`)에서 건폐율이 `0%`로 내려오고 **총괄표제부(`RECAP`)**에 단지 전체 건폐율·용적률이 존재하므로 이를 구분합니다.
   - 현재 건폐율·용적률, 대지·건축·연면적, 층수, 주차대수, 사용승인일, 공동주택 공시가격, **위반건축물 여부(`is_violation`) 및 등재일(`violation_reg_date`)**을 저장합니다.
7. **`building_floors` (건축물 층별현황, `1 : N`)**
   - `1층 소매점(198㎡)`, `2~3층 의원/사무소(398.4㎡)`처럼 한 건물 안의 층별 용도·면적을 저장합니다.

---

### 그룹 ④ 실거래 · 통계 · 주변 환경 그룹 (4개 — 1단계 첫 화면 & 상세 화면 우측·헤더)
8. **`real_transactions` (국토부 매매·전월세 실거래 내역)**
   - 우측 상단 **24개월 시세 추이 그래프**와 우측 하단 **카카오맵 인근 유사거래 핀(마우스오버 툴팁 & 클릭 비교표)**의 원천 데이터입니다.
   - **`pnu` Optional(`NULL` 허용) 설계 이유**: 국토부 실거래가 데이터에서 단독·상업용 부동산은 개인정보 보호를 위해 지번이 `123*` 형태로 마스킹되어 제공됩니다. 정확한 필지(`pnu`) 매칭이 불가능한 거래라도 버리지 않고 `pnu = NULL`, `bjd_code`(법정동) 및 `jibun_raw`로 보존하여 **동네 평균 시세 추이와 월간 거래량 통계에 누락 없이 반영**합니다.
   - **`mgm_bldrgst_pk` Optional(`NULL` 허용) 설계 이유**: 순수 토지·임야 실거래는 건물이 없으므로 `NULL`을 허용합니다.
9. **`region_monthly_stats` (읍·면·동 · 유형별 월간 집계 테이블)**
   - 1단계 메인 화면의 **최다 거래 지역 TOP 5**와 **유형별(아파트·토지·연립) 연/분기/월 시세 추이 모달**을 띄울 때 매번 수만 건의 실거래 원본을 `GROUP BY` 하면 속도가 느려집니다.
   - 월별 배치로 미리 집계해 두어 첫 화면 진입 시 **0.05초 이내 즉시 응답**하도록 분리한 통계 전용 테이블입니다.
10. **`local_issues` (읍·면·동 동네 이슈 롤링 티커)**
    - 2단계 상세 화면 진입 시 상단 헤더에서 롤링되는 해당 지역 개발 호재·도청 고시 뉴스를 `bjd_code` 기준으로 매칭합니다.
11. **`env_hazard_facilities` (환경유해시설 위치 — FK 없는 공간 검색 테이블)**
    - 양돈농가(`PIG_FARM`), 폐수배출(`WASTEWATER`), 대기배출(`AIR_EMISSION`) 시설의 위·경도 좌표를 저장합니다.
    - 특정 필지에 종속된 데이터가 아니므로 외래키(FK) 선으로 묶지 않고, 조회 시 PostgreSQL 내장 **`cube` + `earthdistance` 공간 인덱스**로 기준 필지 반경 **1km 이내 시설과 직선거리(m)**를 실시간 계산합니다.

---

### 그룹 ⑤ AI 브리핑 · 플로팅 챗봇 그룹 (3개 — 좌측 하단 요약 & 우측 하단 챗봇)
12. **`ai_parcel_briefings` (AI 입지·법규 3줄 핵심요점 캐시, `1 : 0..1`)**
    - 사용자가 같은 필지를 조회할 때마다 LLM API를 매번 호출하면 응답 지연(수 초)과 토큰 비용이 발생합니다.
    - 필지당 3줄 핵심 브리핑(`적법·수익`, `건축 여력/보전지구`, `환경·리스크 유의`)과 추정 수익률/전세가율을 1건씩 캐싱해 두고, 공적장부나 실거래 데이터가 갱신될 때만 재분석합니다.
13. **`ai_chat_sessions` (플로팅 AI 중개 어시스턴트 대화 세션, `1 : N`)**
    - 우측 하단 플로팅 챗봇에서 현재 보고 있는 필지(`pnu`) 컨텍스트를 기준으로 시작된 상담 세션을 관리합니다.
14. **`ai_chat_messages` (챗봇 질의응답 메시지 기록, `1 : N`)**
    - 세션 내에서 공인중개사가 질문(`USER`)한 내용(대출·증축·특약 등)과 AI 답변(`ASSISTANT`) 이력을 순서대로 저장합니다.

---

## 4. 과제 평가 · 발표 대비 예상 질문 & 설계 근거 (Q&A)

### Q1. 왜 주소 문자열이 아니라 19자리 `pnu`를 기본키(PK)로 사용했나요?
- 도로명 주소가 없는 임야·농지가 많고, 지번 문자열(`봉성리 산 59-8` vs `봉성리 산59-8`)은 띄어쓰기나 표기 차이로 조인 오류가 발생하기 쉽습니다.
- 브이월드·토지이음·건축물대장 등 모든 국가 공간정보 API와 표준 코드로 호환되면서 일반 대지(`1`)와 산(`2`)을 정확히 분리할 수 있는 **19자리 `pnu`**가 가장 안전하고 빠른 식별자이기 때문입니다.

### Q2. 토지 테이블과 건물 테이블을 하나로 합치지 않고 왜 분리했나요?
- ① 건물이 전혀 없는 나대지·임야 필지는 건물 컬럼 전체가 `NULL`이 되어 불필요한 공간 낭비가 발생하고,
- ② 반대로 하나의 큰 필지(`1 pnu`) 위에 여러 동의 건물(`N building_ledgers`)이 존재하는 집합건축물·복합상가가 있기 때문에 **`1 : 0..N` 정규화 분리**가 데이터 무결성에 맞습니다.

### Q3. 공공데이터 API가 있는데 왜 DB에 데이터를 저장·캐싱(`synced_at`, `region_monthly_stats`)하나요?
- 실제 국토교통부 건축HUB API 검증 과정에서 낮 시간대 **`503 SERVICETIMEOUT_ERROR` 간헐적 장애**와 수 초의 응답 지연을 확인했습니다.
- 대시보드의 빠른 사용자 경험(0.1초대 응답)과 외부 API 장애 방어를 위해 **DB 적재·캐시 우선 조회 + `synced_at` 기준 갱신** 아키텍처를 채택했습니다.

### Q4. PostGIS 대신 `cube` + `earthdistance`를 선택한 이유는 무엇인가요?
- 우리 서비스의 핵심 공간 연산은 복잡한 다각형 교차가 아니라 **기준 좌표 반경 `100m → 200m → 500m → 1km` 내 점(Point) 거리 검색**입니다.
- PostgreSQL 18 기본 내장 확장인 `cube` + `earthdistance`와 GiST 인덱스를 사용하면 별도 외부 패키지 설치 없이 팀 공용 DB 서버에서 즉시 밀리초 단위 반경 검색을 수행할 수 있어 운영 안정성과 이식성이 높습니다.

### Q5. 좌측 하단의 경고 배지(위반건축물·농취증·환경시설)는 왜 별도 테이블 하나로 안 모았나요?
- 위반 여부는 `building_ledgers.is_violation`, 농취증 여부는 `parcels.requires_farmland_cert`, 보전등급은 `parcel_regulations`, 양돈농가는 반경 1km `env_hazard_facilities`에서 이미 원천 데이터로 관리됩니다.
- 이를 별도 경고 테이블에 중복 저장하면 원천 데이터가 바뀔 때 **데이터 불일치(갱신 이상)**가 생기므로, 정규화 원칙에 따라 원천 테이블에서 조회 시 조합하도록 설계했습니다.

---

## 5. 전체 14개 테이블 · 컬럼별 외부 API 수집 가능 여부 전수 조사

실제 공공데이터포털(`data.go.kr`), 브이월드(`vworld.kr`), 카카오 로컬 API 명세를 전수 조사하여 각 테이블·컬럼을 **① Open API 직접 수집 가능(`✅`)**, **② 공공 파일데이터(CSV/법령) 적재 또는 백엔드 가공(`⚠️`)**, **③ 무료 공공 API 미제공으로 외부 링크·대체 처리 필요(`❌`)**, **④ 자체 LLM·서비스 생성(`🤖`)** 4가지로 구분했습니다.

### 5-1. 한눈에 보는 14개 테이블 데이터 출처 요약

| 그룹 | 테이블명 | 수집 가능 여부 | 실제 데이터 출처 (API / 파일 / 자체 생성) |
|---|---|---|---|
| **기준 코드** | `bjd_regions` | ⚠️ 파일 시드 / API | 행정안전부 `법정동코드 전체자료` TXT/CSV (제주 `50*` 필터링 1회 적재) |
| **기준 코드** | `jeju_ordinance_limits` | ⚠️ 법령 시드 | 국가법령정보센터 「제주특별자치도 도시계획 조례」 별표 기준 ~20개 용도지역 1회 `INSERT` |
| **토지·규제** | `parcels` | ✅ Open API (+ 일부 보완) | **카카오 로컬 주소검색 API** + **브이월드 토지특성속성조회(`getLandCharacteristics`)** |
| **토지·규제** | `land_price_history` | ✅ Open API | **브이월드 개별공시지가속성조회(`getIndvdLandPriceAttr`)** (`stdrYear`별 조회) |
| **토지·규제** | `parcel_regulations` | ✅ Open API (+ SHP 보완) | **브이월드 토지이용계획속성조회(`getLandUseAttr`)** + 브이월드 제주 보전지구 연속주제도 |
| **건축물** | `building_ledgers` | ✅ 대부분 Open API (`❌` 2개 주의) | **국토부 건축HUB 표제부(`getBrTitleInfo`) · 총괄표제부(`getBrRecapTitleInfo`)** + 공동주택가격·K-apt API *(단, **위반건축물·방향**은 무료 Open API 미제공 → 하단 5-3 대안 참고)* |
| **건축물** | `building_floors` | ✅ Open API | **국토부 건축HUB 층별개요(`getBrFlrOulnInfo`)** |
| **실거래·환경** | `real_transactions` | ✅ Open API | **국토부 실거래가 Open API 6종 (`RTMSDataSvc*`)** *(단독·상가·토지는 지번 일부 `*` 마스킹)* |
| **실거래·환경** | `region_monthly_stats` | ⚙️ DB 자체 집계 | 적재된 `real_transactions`를 월별 SQL `GROUP BY` 배치로 자체 생성 |
| **실거래·환경** | `local_issues` | 🌐 무인증 RSS / 시드 | **Google 뉴스 RSS**(`news.google.com/rss/search`, API 키 발급 불필요) 읍·면·동 키워드 수집 + 제주도청 고시·보도자료 |
| **실거래·환경** | `env_hazard_facilities` | ⚠️ 공공 CSV + API | 공공데이터포털 **`제주시_양돈농가현황`**, **`서귀포시_가축분뇨배출시설현황`**, **`제주특별자치도_환경오염물질배출시설사업장현황`** CSV 다운로드 → 카카오 API 좌표 변환 후 적재 |
| **AI·챗봇** | `ai_parcel_briefings` | 🤖 지정 AI API 생성 | DB 내 공적장부·조례·실거래·환경시설 컨텍스트 기반 **지정 AI API**로 3줄 요약 생성 후 캐싱 |
| **AI·챗봇** | `ai_chat_sessions` | 🤖 서비스 내부 생성 | 플로팅 챗봇 상담 시작 시 FastAPI 백엔드 자체 생성 |
| **AI·챗봇** | `ai_chat_messages` | 🤖 서비스 내부 생성 | 사용자 질문 및 LLM 답변 로그 자체 저장 |

---

### 5-2. 주요 테이블 컬럼별 상세 API 필드 매핑표

#### ① `parcels` & `land_price_history` & `parcel_regulations` (토지·공시지가·규제)
| ERD 컬럼명 | 제공 여부 | 호출 API / 데이터셋 | 실제 API 응답 필드명 / 처리 방식 |
|---|---|---|---|
| `pnu` (19자리 PK) | ✅ 조합 생성 | 카카오 로컬 주소검색 API | `address.b_code`(10) + `mountain_yn`(`'1'`/`'2'`) + `main_address_no`(4) + `sub_address_no`(4) |
| `bjd_code`, `is_mountain`, `bun`, `ji` | ✅ Open API | 카카오 로컬 주소검색 API | `b_code`, `mountain_yn`, `main_address_no`, `sub_address_no` |
| `jibun_text`, `road_address`, `lat`, `lng` | ✅ Open API | 카카오 로컬 주소검색 API | `address.address_name`, `road_address.address_name`, `y`(위도), `x`(경도) |
| `jimok` (지목) | ✅ Open API | 브이월드 `getLandCharacteristics` | `lndcgrCodeNm` (`대`, `전`, `답`, `임야` 등) |
| `area_sqm` (토지면적) | ✅ Open API | 브이월드 `getLandCharacteristics` | `lndpclAr` (㎡) |
| `official_price_sqm` (공시지가) | ✅ Open API | 브이월드 `getLandCharacteristics` / `getIndvdLandPriceAttr` | `pblntfPclnd` (원/㎡, 연도별 이력은 `stdrYear` 파라미터로 수집) |
| `road_access` (도로접면) | ✅ Open API | 브이월드 `getLandCharacteristics` | `roadSideCodeNm` (`중로한면`, `소로한면`, `세로(가)`, `맹지` 등) |
| `terrain_height` (지형높이) | ✅ Open API | 브이월드 `getLandCharacteristics` | `tpgrphHgCodeNm` (`평지`, `완경사`, `급경사`, `고지` 등) |
| `terrain_shape` (지형형상) | ✅ Open API | 브이월드 `getLandCharacteristics` | `tpgrphFrmCodeNm` (`정방형`, `세장형`, `사다리꼴`, `부정형` 등) |
| `requires_farmland_cert` (농취증) | ⚙️ 백엔드 계산 | `jimok` 기반 자동 판별 | `jimok IN ('전', '답', '과수원')` 이면 `true` |
| `slope_grade` (경사도) | ⚠️ 대체·보완 | 브이월드 `getLandCharacteristics` | 기본은 `tpgrphHgCodeNm`(`완경사` 등) 매핑, 정밀 각도는 산림청 산지정보/DEM GIS 데이터 보완 |
| `elevation_m` (표고 m) | ⚠️ 외부 고도 API / DEM | 국토지리정보원 DEM 또는 Open-Elevation API | 일반 토지 속성 API에는 해발 m 숫자가 없으므로 위·경도(`lat`, `lng`) 기준 고도 API 조회 또는 `NULL` 허용 |
| `school_district` (배정 학군) | ⚠️ 공공 CSV/API | 공공데이터포털 `전국초등학교통학구역표준데이터` / `전국학교학구도연계정보표준데이터` | CSV/SHP 파일데이터 또는 Open API 적재 후 법정동·주소 매핑 |
| `parcel_regulations.*` (용도지역·보전등급) | ✅ Open API (+ SHP) | 브이월드 `getLandUseAttr` (토지이용계획속성) | `prposAreaDstrcCodeNm`에서 용도지역·지구명 수집 (제주 지하수·경관·생태 보전등급 세부 누락 시 브이월드 제주 연속주제도 SHP 병행 적재) |

#### ② `building_ledgers` & `building_floors` (건축물대장 · 아파트 부가정보)
| ERD 컬럼명 | 제공 여부 | 호출 API / 데이터셋 | 실제 API 응답 필드명 / 처리 방식 |
|---|---|---|---|
| `mgm_bldrgst_pk` | ✅ Open API | 국토부 건축HUB `getBrTitleInfo` / `getBrRecapTitleInfo` | `mgmBldrgstPk` |
| `ledger_type` | ⚙️ 백엔드 지정 | 호출 오퍼레이션 구분 | 총괄표제부 응답은 `'RECAP'`, 일반 표제부 응답은 `'TITLE'` 저장 |
| `building_name`, `dong_name` | ✅ Open API | 국토부 건축HUB 표제부/총괄표제부 | `bldNm`, `dongNm` |
| `main_purpose`, `main_structure` | ✅ Open API | 국토부 건축HUB 표제부/총괄표제부 | `mainPurpsCdNm`, `strctCdNm` |
| `plat_area_sqm`, `arch_area_sqm`, `tot_area_sqm`, `vl_rat_estm_tot_area_sqm` | ✅ Open API | 국토부 건축HUB 표제부/총괄표제부 | `platArea`, `archArea`, `totArea`, `vlRatEstmTotArea` *(실제 호출 검증 완료)* |
| `cur_bcr_pct` (건폐율), `cur_far_pct` (용적률) | ✅ Open API | 국토부 건축HUB 표제부/총괄표제부 | `bcRat`, `vlRat` *(아파트는 `getBrRecapTitleInfo`에서 수집, `0`일 때 `archArea/platArea*100` 보정)* |
| `grnd_flr_cnt`, `ugrnd_flr_cnt`, `height_m` | ✅ Open API | 국토부 건축HUB 표제부 | `grndFlrCnt`, `ugrndFlrCnt`, `heit` |
| `hhld_cnt`, `dong_cnt`, `use_apr_date` | ✅ Open API | 국토부 건축HUB 표제부/총괄표제부 | `hhldCnt`, 총괄표제부 `mainBldCnt`(주건축물동수), `useAprDay` |
| `total_parking_cnt` | ✅ Open API | 국토부 건축HUB 표제부/총괄표제부 | `indrAutoUtcnt + oudrAutoUtcnt + indrMechUtcnt + oudrMechUtcnt` 합산 |
| `building_floors.*` (층별 용도·면적) | ✅ Open API | 국토부 건축HUB 층별개요 `getBrFlrOulnInfo` | `flrNoNm`(층명), `mainPurpsCdNm`/`etcPurps`(용도), `area`(면적 ㎡) |
| `official_apt_price` (공동주택 공시가격) | ✅ Open API / CSV | 국토부 `공동주택가격정보서비스` | 공공데이터포털 Open API 또는 연간 공시가격 CSV 파일 적재 |
| `avg_mgmt_fee_manwon` (월평균 관리비) | ⚠️ 부분 Open API | 국토부 `K-apt 공동주택관리비 정보제공서비스` | **의무관리대상 대단지 아파트(150~300세대 이상)**만 제공, 소규모 빌라·상가는 `NULL` 처리 |
| **`is_violation`, `violation_reg_date`, `violation_summary`** | **❌ 무료 Open API 미제공** | **세움터 / 정부24 / 일사편리 원문** | 공공데이터포털 건축HUB Open API에서는 정책상 **위반건축물 여부가 제외되어 내려옴** → 아래 `5-3` 해결책 적용 |
| **`direction` (주출입구/거실 향)** | **❌ 무료 Open API 미제공** | 건축 도면 / 중개사 직접 입력 | 건축물대장 텍스트 API에 향(`남향` 등) 필드 없음 → `NULL` 허용(`'-'` 표시) 및 시연/수동 입력 시에만 표기 |

#### ③ `real_transactions` (국토교통부 실거래가 6종 Open API)
| 부동산 유형 | 공공데이터포털 서비스명 (`apis.data.go.kr/1613000/...`) | 주요 수집 필드 및 주의사항 |
|---|---|---|
| **아파트 매매 / 전월세** | `RTMSDataSvcAptTradeDev`, `RTMSDataSvcAptRent` | `dealAmount`/`deposit`, `monthlyRent`, `excluUseAr`, `floor`, `dealYear/Month/Day`, `cdealType`(해제여부), `jibun` **(지번 전체 공개 → `pnu` 정확 매칭 가능)** |
| **연립·다세대 매매 / 전월세** | `RTMSDataSvcRHTrade`, `RTMSDataSvcRHRent` | 지번·건물명 공개 → `pnu` 매칭 가능 |
| **단독·다가구 매매 / 전월세** | `RTMSDataSvcSHTrade`, `RTMSDataSvcSHRent` | **개인정보 보호로 지번 일부 마스킹(`123*`)** → `jibun_raw` 저장, `pnu = NULL` 허용 후 법정동(`bjd_code`) 시세 추이에 활용 |
| **상업·업무용 매매** | `RTMSDataSvcNrgTrade` | **지번 일부 마스킹(`123*`)** → 면적·준공연도·용도지역 후보 매칭 또는 `pnu = NULL` 법정동 시세 통계 활용 |
| **토지 매매** | `RTMSDataSvcLandTrade` | **지번 일부 마스킹(`산5*`, `281*`)** → `jibun_raw` 보존 및 `bjd_code` 단위 평당가 추이 집계 활용 |

---

### 5-3. 무료 공공 API 미제공 2개 항목에 대한 팀 구현 전략 (중요)

회의에서 정리한 **"API로 제공되지 않는 항목은 발급·원문 링크로 연결한다"**는 원칙에 따라 아래 두 항목은 무리하게 크롤링하지 않고 다음과 같이 명확히 처리합니다.

1. **위반건축물 여부 · 등재일 · 위반내역 (`is_violation`, `violation_reg_date`, `violation_summary`)**
   - **원인**: 세움터·정부24 열람본에는 `[위반건축물]`이 표시되지만, 공공데이터포털 건축물대장 Open API 응답에서는 정책상 해당 필드가 제공되지 않습니다. *(유료 사설 스크래핑 API인 코드에프·틸코 등을 쓰지 않는 한 실시간 자동 조회 불가)*
   - **구현 방안**:
     - **자동 의심 감지**: 표제부 현재 건폐율(`cur_bcr_pct`) 또는 용적률(`cur_far_pct`)이 `jeju_ordinance_limits` 조례 상한을 초과하면 **`조례 상한 초과 (위반 여부 원문 확인 필요)`** 배지 자동 표시
     - **공식 원문 링크 연결**: 프로토타입 좌측 ③번 카드 하단 안내문구처럼 **`[일사편리 ↗]` / `[세움터·정부24 ↗]` 원문 열람 링크**를 필수 제공
     - **시연 데이터 지원**: DB 컬럼(`is_violation`, `violation_reg_date`, `violation_summary`)은 그대로 유지해 시연용 샘플 필지(예: 함덕리 위반건축물 케이스)나 중개사 수동 확인 건을 정상 표시

2. **건물/호실 방향 (`direction`: 남향·남동향 등)**
   - **원인**: 건축물대장 Open API 표준 항목에 방향(향) 필드가 없으며 도면(현황도)에만 존재합니다.
   - **구현 방안**: DB에서 `NULL`을 허용하고, 값이 없을 때는 화면에 `'-'`(또는 `도면 확인`)으로 표시하며 시연 필지·수동 입력 데이터가 있을 때만 노출합니다.

---

## 6. 현재 팀 보유 API(1~16 + V-World) 및 파일(f1~f5) 실물 대조 결과

팀에서 발급받은 **API 16종(`#1`~`#16`)**, `.env`에 등록된 **`VWORLD_API_KEY`**, 그리고 `data/` 폴더 내 **실제 CSV 파일 5종(`f1`~`f5`)의 컬럼 헤더를 직접 열어 ERD와 1:1 대조**한 결과입니다.

### 6-1. 보유 API 목록 (`#1` ~ `#16` + `VWORLD`) ↔ ERD 매핑표

| 번호 | 보유 API / 키 항목 | 매핑 ERD 테이블 | 실제 역할 및 대조 결과 |
|---|---|---|---|
| **1** | 카카오디벨로퍼스 REST KEY | `parcels`, `env_hazard_facilities` | 주소 → 법정동코드(`b_code`), 산 여부(`mountain_yn`), 본번·부번, 위·경도(`x`, `y`) 변환 및 `f4` 배출시설 주소 지오코딩 |
| **2** | 카카오디벨로퍼스 JS KEY | 프론트엔드 지도 UI | 상세 화면 우측 하단 카카오맵 렌더링 및 반경 유사거래 핀·툴팁 표시 |
| **3** | 국토교통부_단독/다가구 전월세 실거래가 | `real_transactions` | `property_type='HOUSE'`, `deal_type='JEONSE'/'WOLSE'` *(지번 일부 `*` 마스킹)* |
| **4** | 국토교통부_단독/다가구 매매 실거래가 | `real_transactions` | `property_type='HOUSE'`, `deal_type='SALE'` *(지번 일부 `*` 마스킹)* |
| **5** | 국토교통부_공장 및 창고 등 매매 실거래가 | `real_transactions` | `property_type='FACTORY_WAREHOUSE'`, `deal_type='SALE'` *(창고·공장 실거래 확장 지원)* |
| **6** | 국토교통부_오피스텔 매매 실거래가 | `real_transactions` | `property_type='OFFICETEL'`, `deal_type='SALE'` *(전월세 필요 시 오피스텔 전월세 API 추가 신청 가능)* |
| **7** | 국토교통부_연립다세대 전월세 실거래가 | `real_transactions` | `property_type='VILLA'`, `deal_type='JEONSE'/'WOLSE'` (`pnu` 매칭 가능) |
| **8** | 국토교통부_아파트 분양권전매 실거래가 | `real_transactions` | `property_type='APT'`, `deal_type='PRESALE'` (분양권 거래 구분 적재) |
| **9** | 국토교통부_상업업무용 부동산 매매 실거래가 | `real_transactions` | `property_type='COMMERCIAL'`, `deal_type='SALE'` *(지번 일부 `*` 마스킹)* |
| **10** | 국토교통부_토지 매매 실거래가 | `real_transactions` | `property_type='LAND'`, `deal_type='SALE'` *(지번 일부 `*` 마스킹, `bjd_code` 평당가 통계 핵심)* |
| **11** | 국토교통부_연립다세대 매매 실거래가 | `real_transactions` | `property_type='VILLA'`, `deal_type='SALE'` (`pnu` 매칭 가능) |
| **12** | 국토교통부_아파트 전월세 실거래가 | `real_transactions` | `property_type='APT'`, `deal_type='JEONSE'/'WOLSE'` (전세가율 계산 핵심) |
| **13** | **국토교통부_아파트 매매 실거래가 상세 자료** | `real_transactions` | `property_type='APT'`, `deal_type='SALE'` — 도로명·해제여부 등 상세 컬럼 포함 **(아파트 매매 주력 사용)** |
| **14** | 국토교통부_아파트 매매 실거래가 자료 | `real_transactions` | `#13` 상세 자료와 중복(하위호환)되므로 **`#13`만 적재해 중복 `INSERT` 방지 권장** |
| **15** | **국토교통부_토지이용규제정보서비스** (`arLandUseInfoService`) | `parcel_regulations` (행위제한 보완) | 시군구코드 + 용도지역코드 기준 **토지이용 행위제한 법령·조례 내용** 조회 *(⚠️ 주의: 19자리 `PNU`로 지목·면적·공시지가를 주는 API가 아니므로 아래 `VWORLD_API_KEY`와 반드시 함께 사용)* |
| **16** | **국토교통부_건축HUB_건축물대장정보 서비스** (`BldRgstHubService`) | `building_ledgers`, `building_floors` | 총괄표제부(`getBrRecapTitleInfo`), 표제부(`getBrTitleInfo`), 층별개요(`getBrFlrOulnInfo`)로 건폐율·용적률·면적·층수·주차·층별현황 수집 |
| **추가 확인** | **브이월드 Open API 키 (`VWORLD_API_KEY`)** *(현재 `.env` 등록 확인됨)* | `parcels`, `land_price_history`, `parcel_regulations` | **필수 핵심 키**: 19자리 `pnu` 기반 지목·면적·도로접면·지형(`getLandCharacteristics`), 연도별 공시지가(`getIndvdLandPriceAttr`), 필지별 용도지역·보전지구(`getLandUseAttr`) 수집 |

---

### 6-2. 보유 CSV 파일 5종 (`data/` 실물 컬럼 검사 결과) ↔ ERD 대조

실제 `data/` 폴더에 들어있는 CSV 5개 파일의 컬럼 구조를 확인한 결과, **개별 주소(반경 1km 좌표 변환 가능) 파일과 읍·면·동/시도 단위 통계 파일이 섞여 있어 구분 적재가 필요**합니다.

| 파일 번호 | 실제 파일명 (`data/`) | 실제 CSV 컬럼 헤더 | ERD 매핑 및 주의사항 (중요) |
|---|---|---|---|
| **f1** | `제주특별자치도_가축통계정보_20211221.csv` | `시도명, 축종별, 연도, 호수, 두수, 데이터기준일자` | 제주도 전체 연도별 총계 통계 → 특정 필지 반경 검색용이 아닌 도 전체 참고 지표용 |
| **f2** | `제주특별자치도_읍면동별_돼지_농가_20211221.csv` | `시도명, 시군구명, 읍면동명, 읍면동코드(8자리), 분류, 주사육업종, 농가수, 사육두수, 데이터기준일자` | **⚠️ 개별 농장 주소/좌표 없음!** `읍면동코드(8자리) + '00'` = `bjd_regions.bjd_code(10자리)`로 매칭 가능 → *"애월읍 관내 양돈농가 16호(40,358두)"* 처럼 **읍·면·동 단위 축산 밀집도 경고**에 활용 |
| **f3** | `제주특별자치도_읍면동별_소_농가_20211221.csv` | `시도명, 시군구명, 읍면동명, 읍면동코드(8자리), 분류, 주사육업종, 농가수, 사육두수, 데이터기준일자` | `f2`와 동일하게 개별 좌표 없음 → `읍면동코드(8자리) + '00'`으로 `bjd_code` 매칭 후 읍·면·동 축산 현황 보조 지표로 활용 |
| **f4** | **`제주특별자치도_환경오염물질배출시설사업장현황_20250131.csv`** | **`시설명, 소재지(도로명주소), 업종별, 대기종별, 수질종별, 데이터기준일자`** | **✅ 개별 사업장 도로명 주소(`소재지`) 보유!** → `#1 카카오 REST API`로 위·경도(`lat`, `lng`) 변환 후 **`env_hazard_facilities`에 적재하면 반경 1km 직선거리(`740m` 등) 계산 100% 가능** |
| **f5** | `제주특별자치도_환경오염물질배출시설현황_20260630.csv` | `구분, 도, 제주시, 서귀포시, 데이터기준일자` | 대기 1~5종 시군구별 개수 요약표 → 개별 좌표 없으므로 시군구 통계 참고용 |

---

### 6-3. 현재 보유 목록 기준 즉시 구현 가능 범위 & 추가 보완 체크리스트

1. **현재 보유 키·파일만으로 즉시 100% 구현 가능한 영역**
   - 주소 검색 & 산(`산 59-8`) 필지 PNU 변환 (`#1 카카오 REST`) + 지도 핀 UI (`#2 카카오 JS`)
   - 토지 지목·면적·공시지가·도로접면·지형·용도지역 (`VWORLD_API_KEY`) + 행위제한 상세 (`#15 토지이용규제정보서비스`)
   - 건축물대장 건폐율·용적률·면적·층수·주차·층별현황 (`#16 건축HUB`)
   - 전 유형(아파트·연립·단독·오피스텔·상업용·공장창고·토지·분양권) 매매·전월세 실거래 및 24개월 그래프·유사거래 지도 (`#3`~`#13`)
   - 반경 1km 환경오염물질 배출사업장(대기·수질) 직선거리 경고 (`f4` + `#1 카카오 지오코딩`) + 읍·면·동별 양돈·축산 농가 밀집 경고 (`f2`, `f3`)

2. **필요 시 추가로 받으면 좋은 선택 데이터 (없어도 대체 운영 가능)**
   - **양돈농가 개별 거리(`850m` 등)까지 표시하고 싶을 때**: 현재 `f2`는 읍·면·동 합계만 있으므로, 공공데이터포털에서 개별 주소가 포함된 `제주특별자치도 제주시_양돈농가현황` / `서귀포시_가축분뇨배출시설현황` / `악취배출시설현황` CSV 추가 다운로드 *(안 받을 경우 `f2` 기반으로 "해당 읍·면·동 내 양돈농가 N곳 위치"로 경고 문구 조정)*
   - **아파트 공시가격 · 관리비 · 학군 표시 (선택)**: `국토교통부_공동주택가격정보서비스`, `K-apt 공동주택관리비 API`, `전국초등학교통학구역표준데이터 CSV` *(미적재 시 `NULL` 처리)*
   - **시드 데이터로 자체 구축할 마스터 2종**: `bjd_regions`(제주 법정동 코드), `jeju_ordinance_limits`(제주 도시계획조례 용도지역별 건폐율·용적률 상한표)

---

## 7. 프로젝트 전체 데이터 수집처 총정리 (사이트 URL · 검색어 · 수집 전략)

현재 보유한 API·파일 외에, 대시보드의 **모든 화면(1단계 메인·모달 + 2단계 공적장부·조례·실거래·지도·이슈·AI 챗봇)**을 빈칸 없이 완성하기 위해 데이터를 받아와야 하는 **전체 외부 출처 18곳**을 영역별로 총정리했습니다.

### 7-1. 기준 코드 · 제주 조례 · 법령 (DB 초기 시드 구축용)

| 구분 | 적재 테이블 | 어디서 받아오나 (사이트 / 경로) | 검색어 / 수집 방법 | 상태 |
|---|---|---|---|---|
| **1. 법정동 코드 전체** | `bjd_regions` | **행정표준코드관리시스템** (`https://www.code.go.kr`) | `코드검색 > 법정동 > 법정동코드 전체자료` TXT 다운로드 후 `50*`(제주) + `존재`만 필터링 1회 적재 | 📥 다운로드 필요 |
| **2. 제주 건폐율·용적률 상한** | `jeju_ordinance_limits` | **국가법령정보센터** (`https://www.law.go.kr`) 또는 **자치법규정보시스템** (`https://www.elis.go.kr`) | 자치법규 검색: **`제주특별자치도 도시계획 조례`** (용도지역별 건폐율·용적률 상한 조항/별표 기준 ~20개 행 SQL 시드 `INSERT`) | 📝 조례 시드 작성 |
| **3. 제주 보전지구 행위제한 기준** | AI 프롬프트 / `parcel_regulations` 해설 | **국가법령정보센터** (`https://www.law.go.kr`) | 자치법규 검색: **`제주특별자치도 보전지역 관리에 관한 조례`** (지하수·경관·생태 등급별 건축 제한 기준 → AI 브리핑·챗봇 근거 규칙 활용) | 📝 조례 참조 |

---

### 7-2. 필지 · 토지 · 공간 · 표고/경사 데이터

| 구분 | 적재 테이블 | 어디서 받아오나 (사이트 / 경로) | 검색어 / 수집 방법 | 상태 |
|---|---|---|---|---|
| **4. 주소 변환 · 지도 핀** | `parcels` / 프론트 지도 | **카카오디벨로퍼스** (`https://developers.kakao.com`) | 로컬 주소검색 REST API(`#1`) + Maps Web JS SDK(`#2`) | ✅ 보유 완료 |
| **5. 토지특성 · 공시지가 · 용도지역 · 지적도** | `parcels`, `land_price_history`, `parcel_regulations` | **브이월드 오픈플랫폼** (`https://www.vworld.kr`) | 보유 중인 `VWORLD_API_KEY`로 마이페이지에서 **`토지특성속성조회`**, **`개별공시지가속성조회`**, **`토지이용계획속성조회`**, *(필요 시)* **`연속지적도 WMS/WFS`** 활용 체크 확인 | ✅ 키 보유 (활용항목 체크) |
| **6. 제주 보전지구 공간 파일 (SHP)** | `parcel_regulations` 보완 | **브이월드 공간정보 다운로드** (`https://www.vworld.kr`) / **제주데이터허브** (`https://www.jejudatahub.net`) | `제주 지하수자원보전`, `제주 경관보전`, `제주 생태계보전` SHP/CSV *(API 응답에 세부 등급이 축약될 때 정밀 매핑용)* | 📥 선택 다운로드 |
| **7. 용도지역별 행위제한 법령** | `parcel_regulations` / 원문 링크 | **공공데이터포털** (`https://www.data.go.kr`) / **토지이음** (`https://www.eum.go.kr`) | `#15 국토교통부_토지이용규제정보서비스` + 상세 도면은 토지이음 외부 링크 연결 | ✅ 보유 완료 |
| **8. 임야 해발고도(표고 m) · 산지경사** | `parcels.elevation_m`, `slope_grade` | **Open-Meteo Elevation API** (`https://api.open-meteo.com/v1/elevation`) / **산림청 산지정보시스템** (`https://www.forestland.go.kr`) | 위·경도(`lat`, `lng`)를 넣으면 무료·무인증으로 해발고도(m) 즉시 반환 / 정밀 산지구분은 공공데이터포털 `산림청_산지구분도` 참고 | 🌐 무료 API 호출 가능 |

---

### 7-3. 건축물대장 · 아파트 공시가격/관리비/학군 데이터

| 구분 | 적재 테이블 | 어디서 받아오나 (사이트 / 경로) | 검색어 / 수집 방법 | 상태 |
|---|---|---|---|---|
| **9. 건축물대장 실시간 API** | `building_ledgers`, `building_floors` | **공공데이터포털** (`https://www.data.go.kr`) | `#16 국토교통부_건축HUB_건축물대장정보 서비스` (총괄표제부·표제부·층별개요) | ✅ 보유 완료 |
| **10. 건축물대장 제주 전체 대용량 파일 (강력 추천)** | `building_ledgers`, `building_floors` 초기 적재 | **건축HUB 건축데이터 민간개방시스템** (`https://open.eais.go.kr`) | `데이터 개방 > 건축물대장(표제부·총괄표제부·층별개요)` 월간 파일 다운로드 → 제주(`50*`)만 필터링해 PostgreSQL에 선적재하면 **`503` 장애 없이 0.05초 조회 가능** | 📥 대량 적재 추천 |
| **11. 공동주택 공시가격** | `building_ledgers.official_apt_price` | **브이월드** (`https://www.vworld.kr`) 또는 **공공데이터포털** (`https://www.data.go.kr`) | 보유한 `VWORLD_API_KEY`의 **`공동주택가격속성조회(getApartHousingPriceAttr)`** 사용 또는 공공데이터포털 `국토교통부_공동주택 공시가격 정보` CSV 다운로드 | ✅ 브이월드 키로 사용 가능 |
| **12. 아파트 월평균 관리비** | `building_ledgers.avg_mgmt_fee_manwon` | **공공데이터포털** (`https://www.data.go.kr`) / **K-apt** (`https://www.k-apt.go.kr`) | 검색어: **`국토교통부_공동주택 단지 목록제공 서비스`** + **`공동주택관리비(공용관리비)정보제공서비스`** 신청 (또는 K-apt 제주 단지 엑셀 다운로드) | 📥 선택 신청/다운로드 |
| **13. 초·중학교 배정 학군** | `parcels.school_district` | **공공데이터포털** (`https://www.data.go.kr`) / **학구도안내서비스** (`https://schoolzone.emac.kr`) | 검색어: **`전국초등학교통학구역표준데이터`**, **`전국학교학구도연계정보표준데이터`** CSV 다운로드 후 제주시·서귀포시 학구 매핑 | 📥 다운로드 필요 |
| **14. 위반건축물 · 등기 원문 확인** | 외부 링크 연결 | **일사편리 제주** (`https://kras.jeju.go.kr`), **세움터** (`https://www.eais.go.kr`), **인터넷등기소** (`https://www.iros.go.kr`) | 무료 Open API 미제공 영역이므로 프로토타입의 `[일사편리 ↗]`, `[등기소 ↗]` 외부 원문 확인 버튼으로 연결 | 🔗 외부 링크 연결 |

---

### 7-4. 실거래가 · 환경유해시설 · 동네 이슈 · AI 엔진

| 구분 | 적재 테이블 | 어디서 받아오나 (사이트 / 경로) | 검색어 / 수집 방법 | 상태 |
|---|---|---|---|---|
| **15. 실거래가 최신 월 갱신 API** | `real_transactions` | **공공데이터포털** (`https://www.data.go.kr`) | 보유 API `#3`~`#13` *(선택: 오피스텔 전월세가 필요하면 `국토교통부_오피스텔 전월세 실거래가 자료` 1종만 추가 신청)* | ✅ 보유 완료 |
| **16. 실거래가 과거 5개년 일괄 CSV (강력 추천)** | `real_transactions`, `region_monthly_stats` 초기 적재 | **국토교통부 실거래가 공개시스템** (`https://rt.molit.go.kr`) | 상단 **`실거래가 자료제공`** 메뉴 → `제주특별자치도` 유형별(아파트·연립·단독·상업·토지 등) 연간 CSV 일괄 다운로드 후 DB 적재 *(수천 번 API 호출 없이 5개년 차트·통계 즉시 구축)* | 📥 대량 적재 추천 |
| **17. 양돈농가·악취시설 개별 주소 CSV** | `env_hazard_facilities` (반경 1km 거리 계산) | **공공데이터포털** (`https://www.data.go.kr`) | 현재 `f4`(배출사업장)는 주소 보유 완료. 양돈장 `850m` 직선거리 계산을 위해 **`제주특별자치도 제주시_양돈농가현황`**, **`제주특별자치도 서귀포시_가축분뇨배출시설현황`**, **`제주특별자치도_악취배출시설현황`** CSV 추가 다운로드 후 카카오 API로 좌표 변환 적재 | 📥 추가 다운로드 권장 |
| **18. 동네 이슈 롤링 뉴스 (키 불필요)** | `local_issues` | **Google 뉴스 RSS** (`https://news.google.com/rss/search`) / **제주도청 고시·보도자료** (`https://www.jeju.go.kr`) | `q=제주시+아라동+개발+OR+도로&hl=ko&gl=KR&ceid=KR:ko` 형태로 호출해 제주 지역 언론 기사 제목·링크·발행일 XML 수집 *(회원가입·API 키 발급 불필요, 실제 응답 검증 완료)* | 🌐 무료·무인증 즉시 사용 |
| **19. AI 브리핑 · 플로팅 챗봇 엔진** | `ai_parcel_briefings`, `ai_chat_*` | **과정/프로젝트 지정 AI API** | 제공된 지정 AI API 연동 (별도 개인 LLM 키 추가 발급 불필요) | ✅ 지정 AI API 사용 |

---

## 8. 데이터 적재 범위(최근 5개년) 및 매일 오전 09:00 자동 최신화 아키텍처

대시보드 차트 요건, 공공 API 일일 호출 트래픽 한도, 강의실 메인 DB 서버 운영 환경을 모두 고려하여 **"초기 1회 5개년 백필(Backfill) + 매일 오전 09:00 증분 최신화(Incremental Sync)"** 하이브리드 구조로 설계·구현했습니다.

### 8-1. 왜 초기 적재 범위를 '최근 5년치(60개월)'로 확정했나요?
1. **UI 차트 요구사항과 100% 일치**: 확정된 프로토타입 화면 중 가장 긴 시계열 차트가 1단계 모달의 **최근 5개년(`2022 ~ 2026`) 연도별 평균 거래가 추이**이며, 2단계 상세 화면은 **24개월 추이**입니다.
2. **DB 성능 및 노이즈 방지**: 2006년(20년치) 데이터까지는 실제 화면과 현재 시세 비교(인근 유사거래)에 쓰이지 않으면서 테이블·인덱스 크기만 비대화시킵니다. 최근 5개년(60개월) 실거래 데이터만으로도 모든 연·분기·월 차트와 반경 1km 유사거래 비교가 빈칸 없이 채워집니다.
3. **개별 필지 공적장부(약 90만 필지)의 On-Demand 캐싱 전략**: 제주 전체 90만 필지를 사전 크롤링하면 API 일일 한도를 초과하므로, 시연·주요 필지는 `05_warmup_parcels.py`로 사전 워밍업하고 신규 검색 주소는 조회 시 실시간 수집 후 DB(`parcels`, `building_ledgers` 등)에 영구 캐싱합니다. *(캐싱된 필지의 개별공시지가는 최대 27년치 전체 이력이 함께 저장됨)*

---

### 8-2. 매일 오전 09:00 자동 최신화(`06_daily_sync.py`) 동작 원리
매일 아침 5년치 전체를 삭제하고 다시 받으면 시간과 API 호출량이 낭비됩니다. 부동산 거래신고법상 **실거래 신고 기한은 계약일로부터 30일 이내**(계약 해제 신고 포함)이므로 매일 오전 9시에는 **변동 가능성이 있는 구간만 증분 갱신**합니다.

| 단계 | 실행 대상 | 처리 방식 | 예상 소요 시간 |
|---|---|---|---|
| **1단계** | **실거래가 최근 3개월 증분 교체** (`03_load_transactions.py --incremental --months 3`) | 과거 5개년 누적 데이터는 그대로 보존하고, 신규 신고·해제가 반영되는 **최근 3개월(이번 달 + 직전 2개월) 구간만 `DELETE` 후 재수집 `INSERT`** → 전체 `region_monthly_stats` 재집계 | 약 10~15초 *(일일 API 호출량 95% 절감)* |
| **2단계** | **74개 읍·면·동 동네 이슈 갱신** (`04_load_local_issues.py`) | Google 뉴스 RSS로 읍·면·동별 최신 지역 개발·도로·도시계획 뉴스 갱신 | 약 4~5초 |
| **3단계** | **노후 캐시 필지 재동기화** (`05_warmup_parcels.py`) | `parcels` 테이블 중 `synced_at`이 **7일 이상 경과한 필지**(최대 20건) 공적장부 자동 갱신 | 0~10초 |

---

### 8-3. 강의실 PC 전원 환경을 고려한 이중 트리거 스케줄링 (`register_daily_task.ps1`)
강의실 중앙 DB PC는 아침 09:00 정각에 아직 전원이 꺼져 있다가 09:10~09:30경 켜질 수 있습니다. 이를 해결하기 위해 Windows 작업 스케줄러(`ESTATE_Daily_DB_Sync_0900`)에 **이중 안전장치**를 적용했습니다.

1. **트리거 ① 매일 오전 `09:00` 정각 실행**: PC가 켜져 있으면 09:00에 자동 최신화 수행
2. **트리거 ② 부팅·로그온 시 실행 + `StartWhenAvailable` 옵션**: 09:00에 PC가 꺼져 있었더라도 **누군가 PC를 켜고 로그인하는 즉시** 자동으로 실행됨
3. **하루 1회 중복 방지 스탬프 (`logs/.last_daily_sync_date`)**: `--skip-if-ran-today` 플래그가 당일 성공 여부를 체크하여, 같은 날 재부팅하더라도 중복 호출 없이 **하루 딱 1번만 깔끔하게 최신화**되고 실행 이력은 `logs/daily_sync.log`에 기록됩니다.
