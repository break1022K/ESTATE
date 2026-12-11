# 데이터베이스 적재 및 매일 09:00 자동 최신화 스크립트 (`scripts/`)

외래키(FK) 의존성 순서에 맞춰 초기 구축 시 **기준코드(`01`) → 환경시설(`02`) → 전역 필지(`05a`) → 전역 건축물대장(`05b`) → 5개년 실거래(`03`) → 실거래 좌표(`05c`) → 동네 이슈(`04`)** 순으로 적재하며, 이후 **`06_daily_sync.py`**가 매일 오전 09:00(또는 PC 부팅 직후) 자동으로 최신 상태를 유지합니다.

## 공통 유틸리티 (`scripts/_db.py`)
- `load_env()`: 루트 `.env` 로드 (외부 `python-dotenv` 없이도 동작)
- `run_sql(sql)`: `DATABASE_URL` 기준으로 PostgreSQL 실행 (`psycopg` / `psycopg2` / `psql` CLI 자동 선택)
- `build_parcel_codes(...)`: 제주 `'산'` 필지 vs 일반 대지 분기 및 **19자리 `PNU`(`1`/`2`) · 건축물대장 `platGbCd`(`0`/`1`) · 실거래 지번(`123-4`/`산123-4`)** 자동 변환

## 스크립트 구성표

| 파일명 | 적재 대상 테이블 | 데이터 출처 및 작업 내용 |
|---|---|---|
| **`01_seed_master.py`** | `bjd_regions`, `jeju_ordinance_limits` | V-World 행정구역 API 제주 법정동·법정리 199개 + 제주 도시계획조례 건폐율·용적률 상한 23종 적재 |
| **`02_load_env_hazards.py`** | `env_hazard_facilities` | `data/` 폴더 배출사업장·양돈/축산 CSV → 카카오 로컬 API 좌표 변환 및 읍·면·동 밀집 통계 적재 |
| **`05a_load_all_parcels.py`** | `parcels` (+ `real_transactions.pnu`) | 브이월드 토지특성 API로 **제주 전역 196개 법정동·리 전체 토지·임야 필지(~58만 필지)** 전량 적재 및 실거래 `pnu` 매칭 |
| **`05b_load_all_buildings.py`** | `building_ledgers` (+ `real_transactions.mgm_bldrgst_pk`) | 국토부 건축HUB API로 **제주 전역 총괄표제부·표제부** 전량 적재(체크포인트 이어받기 지원) 및 실거래 건물 PK 매칭 |
| **`03_load_transactions.py`** | `real_transactions`, `region_monthly_stats` | 초기 **최근 5개년(60개월)** 제주 전체 실거래 백필 및 `--incremental --months 3` 일일 증분 갱신 + `pnu`/`mgm_bldrgst_pk` 자동 매칭 + 월간 통계 집계 |
| **`05c_geocode_tx_parcels.py`** | `parcels(lat, lng)` | 실거래가 발생한 전체 고유 단지·건물 필지(~5,100곳) 카카오 위·경도 일괄 적재 (반경 1km 유사거래 지도 핀용) |
| **`04_load_local_issues.py`** | `local_issues` | 제주 74개 읍·면·동별 Google 뉴스 RSS 지역 개발·도로·도시계획 기사 수집 적재 |
| **`05_warmup_parcels.py`** | `land_price_history`, `parcel_regulations`, `building_floors`, `ai_parcel_briefings` | 특정 주소 클릭/조회 시 27년 공시지가 이력·세부 규제·층별현황 상세 보강 모듈 *(FastAPI 재사용)* |
| **`06_daily_sync.py`** | 실거래(최근 3개월) + 통계 + 동네이슈 + 노후 필지 | **매일 오전 09:00 자동 증분 최신화 오케스트레이터** (`logs/daily_sync.log` 기록, 당일 중복 실행 방지) |
| **`register_daily_task.ps1`** | Windows 작업 스케줄러 | `ESTATE_Daily_DB_Sync_0900` 등록 (매일 `09:00` + 부팅 로그온 시 당일 미실행분 자동 보완) |
