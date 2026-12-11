-- ============================================================================
-- JEJU ESTATE — 제주 AI 부동산 시세·입지 분석 대시보드 PostgreSQL 18 DDL
-- 기준 문서: Documentation/ERD.md, Documentation/ERD_설계설명서.md
-- 실행 계정:
--   1) 확장(CREATE EXTENSION)은 postgres 슈퍼유저로 1회 실행
--   2) 본 파일(테이블·인덱스)은 반드시 팀 공용 계정(estate_user)으로 실행 (소유권 통일)
-- ============================================================================

BEGIN;

-- ============================================================================
-- 1. 기준 코드 사전 (2개)
-- ============================================================================

CREATE TABLE IF NOT EXISTS bjd_regions (
    bjd_code        VARCHAR(10) PRIMARY KEY,
    sido_name       VARCHAR(20) NOT NULL DEFAULT '제주특별자치도',
    sigungu_name    VARCHAR(20),
    eup_myeon_dong  VARCHAR(30) NOT NULL,
    ri_name         VARCHAR(30),
    is_active       BOOLEAN NOT NULL DEFAULT TRUE
);

COMMENT ON TABLE bjd_regions IS '법정동 코드 마스터 (제주특별자치도 50* 10자리 법정동)';
COMMENT ON COLUMN bjd_regions.bjd_code IS '10자리 법정동코드 (예: 5011014000)';
COMMENT ON COLUMN bjd_regions.eup_myeon_dong IS '읍·면·동명 (동네 이슈 롤링 티커 및 통계 표시명)';

CREATE TABLE IF NOT EXISTS jeju_ordinance_limits (
    ordinance_zone_code VARCHAR(30) PRIMARY KEY,
    zone_name           VARCHAR(50) NOT NULL UNIQUE,
    max_bcr_pct         NUMERIC(5,2) NOT NULL,
    max_far_pct         NUMERIC(6,2) NOT NULL,
    ordinance_ref       VARCHAR(100)
);

COMMENT ON TABLE jeju_ordinance_limits IS '제주특별자치도 도시계획조례 용도지역·지구별 건폐율·용적률 상한 기준';
COMMENT ON COLUMN jeju_ordinance_limits.max_bcr_pct IS '제주 조례 건폐율 상한 (%)';
COMMENT ON COLUMN jeju_ordinance_limits.max_far_pct IS '제주 조례 용적률 상한 (%)';

-- ============================================================================
-- 2. 토지 · 규제 그룹 (3개)
-- ============================================================================

CREATE TABLE IF NOT EXISTS parcels (
    pnu                     VARCHAR(19) PRIMARY KEY CHECK (char_length(pnu) = 19),
    bjd_code                VARCHAR(10) NOT NULL REFERENCES bjd_regions(bjd_code),
    ordinance_zone_code     VARCHAR(30) REFERENCES jeju_ordinance_limits(ordinance_zone_code) ON UPDATE CASCADE ON DELETE SET NULL,
    is_mountain             BOOLEAN NOT NULL DEFAULT FALSE,
    bun                     VARCHAR(4) NOT NULL,
    ji                      VARCHAR(4) NOT NULL DEFAULT '0000',
    jibun_text              VARCHAR(40) NOT NULL,
    road_address            VARCHAR(200),
    jimok                   VARCHAR(20),
    area_sqm                NUMERIC(14,2),
    official_price_sqm      BIGINT,
    road_access             VARCHAR(50),
    terrain_height          VARCHAR(30),
    terrain_shape           VARCHAR(30),
    elevation_m             NUMERIC(7,2),
    slope_grade             VARCHAR(30),
    school_district         VARCHAR(100),
    requires_farmland_cert  BOOLEAN NOT NULL DEFAULT FALSE,
    lat                     DOUBLE PRECISION,
    lng                     DOUBLE PRECISION,
    synced_at               TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE parcels IS '필지·토지 마스터 (중심 허브: 19자리 PNU, 일반=1 / 산=2)';
COMMENT ON COLUMN parcels.pnu IS '19자리 필지고유번호 (법정동10 + 산여부1[1:일반,2:산] + 본번4 + 부번4)';
COMMENT ON COLUMN parcels.requires_farmland_cert IS '농지취득자격증명 필요 여부 (전·답·과수원)';

CREATE INDEX IF NOT EXISTS idx_parcels_bjd_code
    ON parcels (bjd_code);

CREATE INDEX IF NOT EXISTS idx_parcels_earth
    ON parcels USING gist (ll_to_earth(lat, lng))
    WHERE lat IS NOT NULL AND lng IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_parcels_jibun_trgm
    ON parcels USING gin (jibun_text gin_trgm_ops);

CREATE INDEX IF NOT EXISTS idx_parcels_road_addr_trgm
    ON parcels USING gin (road_address gin_trgm_ops);

CREATE TABLE IF NOT EXISTS land_price_history (
    price_id            BIGSERIAL PRIMARY KEY,
    pnu                 VARCHAR(19) NOT NULL REFERENCES parcels(pnu) ON DELETE CASCADE,
    base_year           INT NOT NULL,
    official_price_sqm  BIGINT NOT NULL,
    CONSTRAINT uq_land_price_pnu_year UNIQUE (pnu, base_year)
);

COMMENT ON TABLE land_price_history IS '필지별 연도별 개별공시지가 이력';

CREATE TABLE IF NOT EXISTS parcel_regulations (
    reg_id          BIGSERIAL PRIMARY KEY,
    pnu             VARCHAR(19) NOT NULL REFERENCES parcels(pnu) ON DELETE CASCADE,
    law_category    VARCHAR(30) NOT NULL,
    regulation_name VARCHAR(100) NOT NULL,
    grade_code      VARCHAR(20),
    CONSTRAINT uq_parcel_regulation UNIQUE (pnu, law_category, regulation_name)
);

COMMENT ON TABLE parcel_regulations IS '필지별 지역·지구·제주 보전지구(지하수·경관·생태 등급) 지정 내역';

CREATE INDEX IF NOT EXISTS idx_parcel_regulations_pnu
    ON parcel_regulations (pnu);

-- ============================================================================
-- 3. 건축물 그룹 (2개 — 나대지·임야 필지는 0건)
-- ============================================================================

CREATE TABLE IF NOT EXISTS building_ledgers (
    mgm_bldrgst_pk              VARCHAR(33) PRIMARY KEY,
    pnu                         VARCHAR(19) NOT NULL REFERENCES parcels(pnu) ON DELETE CASCADE,
    ledger_type                 VARCHAR(10) NOT NULL DEFAULT 'TITLE' CHECK (ledger_type IN ('RECAP', 'TITLE')),
    building_name               VARCHAR(100),
    dong_name                   VARCHAR(50),
    main_purpose                VARCHAR(80),
    plat_area_sqm               NUMERIC(18,2),
    arch_area_sqm               NUMERIC(18,2),
    tot_area_sqm                NUMERIC(18,2),
    vl_rat_estm_tot_area_sqm    NUMERIC(18,2),
    cur_bcr_pct                 NUMERIC(12,4),
    cur_far_pct                 NUMERIC(12,4),
    main_structure              VARCHAR(60),
    grnd_flr_cnt                INT DEFAULT 0,
    ugrnd_flr_cnt               INT DEFAULT 0,
    height_m                    NUMERIC(10,2),
    hhld_cnt                    INT DEFAULT 0,
    dong_cnt                    INT DEFAULT 1,
    use_apr_date                DATE,
    total_parking_cnt           INT DEFAULT 0,
    direction                   VARCHAR(30),
    official_apt_price          BIGINT,
    avg_mgmt_fee_manwon         INT,
    is_violation                BOOLEAN NOT NULL DEFAULT FALSE,
    violation_reg_date          DATE,
    violation_summary           VARCHAR(200),
    synced_at                   TIMESTAMPTZ,
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE building_ledgers IS '건축물대장 표제부(TITLE) 및 총괄표제부(RECAP)';
COMMENT ON COLUMN building_ledgers.ledger_type IS 'RECAP(총괄표제부: 아파트 단지 전체 건폐율용) / TITLE(일반 표제부)';
COMMENT ON COLUMN building_ledgers.cur_bcr_pct IS '현재 건폐율 (%, bcRat)';
COMMENT ON COLUMN building_ledgers.cur_far_pct IS '현재 용적률 (%, vlRat)';

CREATE INDEX IF NOT EXISTS idx_building_ledgers_pnu
    ON building_ledgers (pnu);

CREATE INDEX IF NOT EXISTS idx_building_ledgers_name_trgm
    ON building_ledgers USING gin (building_name gin_trgm_ops);

CREATE TABLE IF NOT EXISTS building_floors (
    floor_id        BIGSERIAL PRIMARY KEY,
    mgm_bldrgst_pk  VARCHAR(33) NOT NULL REFERENCES building_ledgers(mgm_bldrgst_pk) ON DELETE CASCADE,
    flr_no_name     VARCHAR(30) NOT NULL,
    main_purpose    VARCHAR(80),
    flr_area_sqm    NUMERIC(12,2)
);

COMMENT ON TABLE building_floors IS '건축물대장 층별현황 (getBrFlrOulnInfo)';

CREATE INDEX IF NOT EXISTS idx_building_floors_bld_pk
    ON building_floors (mgm_bldrgst_pk);

-- ============================================================================
-- 4. 실거래 · 통계 · 주변 환경 그룹 (4개)
-- ============================================================================

CREATE TABLE IF NOT EXISTS real_transactions (
    tx_id                   BIGSERIAL PRIMARY KEY,
    pnu                     VARCHAR(19) REFERENCES parcels(pnu) ON DELETE SET NULL,
    mgm_bldrgst_pk          VARCHAR(33) REFERENCES building_ledgers(mgm_bldrgst_pk) ON DELETE SET NULL,
    bjd_code                VARCHAR(10) NOT NULL REFERENCES bjd_regions(bjd_code),
    jibun_raw               VARCHAR(40),
    property_type           VARCHAR(25) NOT NULL,
    deal_type               VARCHAR(15) NOT NULL,
    contract_date           DATE NOT NULL,
    deal_amount_manwon      BIGINT NOT NULL,
    monthly_rent_manwon     INT NOT NULL DEFAULT 0,
    exclusive_or_land_area  NUMERIC(14,2),
    deal_floor              INT,
    pyeong_price_manwon     BIGINT,
    is_canceled             BOOLEAN NOT NULL DEFAULT FALSE,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE real_transactions IS '국토교통부 매매·전월세 실거래 내역 (지번 마스킹 거래는 pnu NULL 허용)';
COMMENT ON COLUMN real_transactions.property_type IS 'APT / VILLA / HOUSE / OFFICETEL / COMMERCIAL / FACTORY_WAREHOUSE / LAND';
COMMENT ON COLUMN real_transactions.deal_type IS 'SALE / JEONSE / WOLSE / PRESALE';

CREATE INDEX IF NOT EXISTS idx_real_tx_pnu_date
    ON real_transactions (pnu, contract_date DESC);

CREATE INDEX IF NOT EXISTS idx_real_tx_bjd_type_date
    ON real_transactions (bjd_code, property_type, deal_type, contract_date DESC);

CREATE TABLE IF NOT EXISTS env_hazard_facilities (
    facility_id     BIGSERIAL PRIMARY KEY,
    bjd_code        VARCHAR(10) REFERENCES bjd_regions(bjd_code) ON DELETE SET NULL,
    hazard_type     VARCHAR(30) NOT NULL,
    facility_name   VARCHAR(120) NOT NULL,
    road_address    VARCHAR(200),
    industry_type   VARCHAR(60),
    air_grade       VARCHAR(10),
    water_grade     VARCHAR(10),
    risk_level      VARCHAR(20) NOT NULL DEFAULT '확인필요',
    lat             DOUBLE PRECISION,
    lng             DOUBLE PRECISION,
    data_base_date  DATE
);

COMMENT ON TABLE env_hazard_facilities IS '제주 환경유해시설 현황 (양돈·가축분뇨·폐수·대기배출사업장 반경 1km 공간검색용)';

CREATE INDEX IF NOT EXISTS idx_env_hazard_earth
    ON env_hazard_facilities USING gist (ll_to_earth(lat, lng))
    WHERE lat IS NOT NULL AND lng IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_env_hazard_bjd
    ON env_hazard_facilities (bjd_code);

CREATE TABLE IF NOT EXISTS local_issues (
    issue_id        BIGSERIAL PRIMARY KEY,
    bjd_code        VARCHAR(10) NOT NULL REFERENCES bjd_regions(bjd_code) ON DELETE CASCADE,
    headline        VARCHAR(200) NOT NULL,
    source_url      VARCHAR(400),
    published_date  DATE,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE local_issues IS '읍·면·동별 동네 이슈 롤링 뉴스 및 제주도청 고시';

CREATE INDEX IF NOT EXISTS idx_local_issues_bjd_active
    ON local_issues (bjd_code, is_active, published_date DESC);

CREATE TABLE IF NOT EXISTS region_monthly_stats (
    stat_id         BIGSERIAL PRIMARY KEY,
    stat_yyyymm     VARCHAR(6) NOT NULL,
    bjd_code        VARCHAR(10) REFERENCES bjd_regions(bjd_code) ON DELETE CASCADE,
    property_type   VARCHAR(25) NOT NULL,
    deal_count      INT NOT NULL DEFAULT 0,
    avg_deal_manwon BIGINT,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_region_monthly_stats UNIQUE NULLS NOT DISTINCT (stat_yyyymm, bjd_code, property_type)
);

COMMENT ON TABLE region_monthly_stats IS '1단계 메인 화면 및 통계 모달용 월별·지역별·유형별 거래량/평균가 집계';

-- ============================================================================
-- 5. AI 브리핑 · 플로팅 챗봇 그룹 (3개)
-- ============================================================================

CREATE TABLE IF NOT EXISTS ai_parcel_briefings (
    pnu                 VARCHAR(19) PRIMARY KEY REFERENCES parcels(pnu) ON DELETE CASCADE,
    line1_legal_profit  TEXT NOT NULL,
    line2_bcr_zoning    TEXT NOT NULL,
    line3_env_risk      TEXT NOT NULL,
    est_yield_pct       NUMERIC(6,2),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE ai_parcel_briefings IS '좌측 하단 AI 입지·법규 핵심 요점(3줄) 필지별 캐시';

CREATE TABLE IF NOT EXISTS ai_chat_sessions (
    session_id  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pnu         VARCHAR(19) REFERENCES parcels(pnu) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE ai_chat_sessions IS '우측 하단 플로팅 AI 중개 어시스턴트 대화 세션';

CREATE INDEX IF NOT EXISTS idx_ai_chat_sessions_pnu
    ON ai_chat_sessions (pnu);

CREATE TABLE IF NOT EXISTS ai_chat_messages (
    msg_id      BIGSERIAL PRIMARY KEY,
    session_id  UUID NOT NULL REFERENCES ai_chat_sessions(session_id) ON DELETE CASCADE,
    role        VARCHAR(15) NOT NULL CHECK (role IN ('USER', 'ASSISTANT', 'SYSTEM')),
    content     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE ai_chat_messages IS '플로팅 AI 중개 어시스턴트 세션별 질의응답 메시지 이력';

CREATE INDEX IF NOT EXISTS idx_ai_chat_messages_session
    ON ai_chat_messages (session_id, created_at ASC);

COMMIT;
