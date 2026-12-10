# ESTATE 프로젝트 작업 기록 (Agent.md)

팀 프로젝트 진행 중 확정된 기술 스택, 환경 설정, API 검증 결과 및 인프라 구성 내역을 기록하는 문서입니다.  
*(보안상 실제 API 키, DB 비밀번호, 서버 IP 등 민감정보는 기재하지 않고 팀 내부 채널로만 공유합니다.)*

---

## 확정 기술 스택
- **Backend**: Python / FastAPI
- **Database**: PostgreSQL 18
- **External APIs**:
  - 국토교통부 건축HUB 건축물대장정보 서비스 (`BldRgstHubService`)
  - 카카오 로컬(주소검색) / 지도 API

---

## Git 커밋·푸시 및 작업 기록 규칙 (필수)
- **전체 GitHub 업데이트 이력 자동 기록**: 누가 언제 어떤 브랜치에 푸시했는지 `Documentation/업데이트기록.md`에 **GitHub Actions(`.github/workflows/update-commit-log.yml`)가 한국시간(KST) 기준으로 자동 기록**한다. *(충돌 방지를 위해 팀원이 `업데이트기록.md`를 직접 수동 편집하지 않는다.)*
- **개인별 작업·프롬프트 기록**: 팀원 전원(김대훈, 이우정, 현정열, 김도현, 임유빈)은 커밋·푸시할 때마다 각자 본인 파일(`Documentation/프롬프트/<이름>_프롬프트.md`)에 날짜, 작업 목적, 사용 프롬프트, 변경 요약을 기록한다. *(개인별 파일 분리로 5인 동시 작업 시 Git 머지 충돌 방지)*
- **팀 공용 핵심 변경 기록**: 프로젝트 구조, DB 스키마, 외부 API 규칙, 공통 설정 등 팀 전체에 영향을 주는 변경은 `main` 반영 시 본 문서(`Agent.md`) 작업 로그에도 요약 추가한다.
- **민감정보 기록 금지**: `.env`, API 키, DB 비밀번호, 실제 서버 IP 등은 커밋 및 모든 문서에서 절대 제외한다.

---

## 작업 로그

### 2026-12-08 — 초기 협업 환경 세팅
- **`.gitignore` 구성**
  - FastAPI(Python) + PostgreSQL 기준으로 환경 변수(`.env`, `*.env`, `.env.*`), 가상환경(`.venv/`, `venv/`), 파이썬 캐시(`__pycache__/`, `*.pyc` 등), PostgreSQL 로컬 데이터/덤프(`pgdata/`, `*.dump`), IDE/OS/로그 파일 제외
  - 팀 공유 템플릿 `.env.example`만 예외(`!.env.example`)로 추적 허용
- **`.env.example` 템플릿 생성**
  - 필수 환경 변수 목록 정의: `DATABASE_URL`, `PUBLIC_DATA_API_KEY`, `KAKAO_REST_API_KEY`, `KAKAO_JS_KEY`
- **브랜치 구성**: `main` 반영 후 개인 작업 브랜치(`GUGU`) 생성 및 원격 푸시

---

### 2026-12-09 — 공공 API 검증 및 중앙 DB 서버 구축

#### 1. 국토교통부 건축물대장(표제부) API 연동 검증
- **엔드포인트 확인**: `https://apis.data.go.kr/1613000/BldRgstHubService/getBrTitleInfo` (`_type=json`)
- **건폐율 및 주요 응답 필드 실데이터 검증 완료**
  - 대지면적(`platArea`), 건축면적(`archArea`), **건폐율(`bcRat`, %)**, 연면적(`totArea`), 용적률산정연면적(`vlRatEstmTotArea`), **용적률(`vlRat`, %)**, 층수(`grndFlrCnt`, `ugrndFlrCnt`), 높이(`heit`), 구조(`strctCdNm`), 주용도(`mainPurpsCdNm`), 사용승인일(`useAprDay`) 등 확인
- **건물 유형별 조회 전략 확정**
  - **일반건축물(단일 건물)**: 표제부(`getBrTitleInfo`)에서 `bcRat`, `vlRat` 직접 반환
  - **아파트·다동 단지(집합건축물)**: 개별 동 표제부에서는 `platArea=0`, `bcRat=0`, `vlRat=0`으로 반환되므로 **총괄표제부(`getBrRecapTitleInfo`) 우선 조회** 필요
  - **미기재 구건물 보정**: `bcRat=0`이면서 `platArea > 0`, `archArea > 0`인 경우 백엔드에서 `archArea / platArea * 100`으로 계산
- **카카오 주소검색 API 연계 파이프라인 검증**
  - 도로명/지번 주소 입력 → 카카오 로컬 주소검색 API로 법정동코드(`b_code`: 앞 5자리 `sigunguCd` + 뒤 5자리 `bjdongCd`), 대지구분(`platGbCd`), 본번(`bun`), 부번(`ji`), 좌표(`x`, `y`) 자동 추출 → 건축물대장 API 파라미터로 연계
- **개인정보 및 대시보드 설계 원칙 정리**
  - 표제부/총괄표제부 Open API에는 소유자 이름·연락처 등 개인정보가 포함되지 않음 확인
  - 추후 FastAPI 구현 시 Pydantic 응답 모델(화이트리스트)로 필요한 건물 스펙 필드만 선별 반환하고, 화면에 공공데이터 출처 표기(`국토교통부 건축물대장`) 적용
  - 공공데이터포털 간헐적 `503 SERVICETIMEOUT_ERROR` 대응을 위해 **대시보드 통계·목록은 PostgreSQL DB 적재/캐싱 데이터 조회**로 처리하고, 실시간 API는 신규 주소 보완 및 갱신용으로 활용

#### 2. 팀 공용 중앙 PostgreSQL 18 DB 서버 구축 (내부망 공유)
- **PostgreSQL 18 설정**
  - `postgresql.conf`: `listen_addresses = '*'` (포트 `5432`) 확인
  - `pg_hba.conf`: 백업(`pg_hba.conf.bak`) 후 강의실 내부망 대역에 대해 **`estate` DB + `estate_user` 계정 전용 `scram-sha-256` 원격 접속 규칙** 추가 및 즉시 리로드(`pg_reload_conf`)
  - 보안상 `postgres` 슈퍼유저 및 기타 로컬 DB는 원격 접속 차단 유지
- **Windows 방화벽 설정**
  - 인바운드 TCP `5432` 포트 허용 규칙(`PostgreSQL 18 (ESTATE Team LAN)`, 내부망 대역 한정) 등록 확인
- **DB 및 팀 전용 계정 생성·검증**
  - 비슈퍼유저 팀 계정 `estate_user` 및 전용 데이터베이스 `estate` (`UTF8`, 소유자 `estate_user`, `public` 스키마 권한 부여) 생성
  - 내부망 IP `5432` 포트로 `estate_user` → `estate` 접속 및 테이블 생성/삭제 테스트 통과, 타 DB 원격 접근 차단 검증 완료
- **팀 협업 운영 규칙**
  - 테이블 소유권·권한 충돌(`permission denied`) 방지를 위해 DB 서버 PC 본인 포함 **팀원 전원 `estate_user` 계정으로 `estate` DB 작업**
  - 테이블 스키마 변경(`CREATE` / `ALTER` / `DROP`)은 팀 사전 공유 후 반영하고 SQL 기록 유지
  - 메인 DB PC 작업 중 절전 모드 해제 유지, 재부팅 시 내부 IP 변동 여부 확인 *(향후 원격/24시간 협업 필요 시 클라우드 PostgreSQL로 `.env`의 `DATABASE_URL`만 교체해 전환 가능)*

---

### 2026-12-10 — 협업 문서 구조(`Documentation/`) 생성 및 기록 규칙 수립
- **`Documentation/` 폴더 및 5인 팀 문서 양식 생성** (내용 미기입, 형식 템플릿만 구성)
  - `Documentation/회의록/회의록_양식.md`
  - `Documentation/프롬프트/<이름>_프롬프트.md` (김대훈, 이우정, 현정열, 김도현, 임유빈)
  - `Documentation/프로젝트기획서.md`, `Documentation/역할분담표.md`, `Documentation/문서관리로테이션.md`
- **커밋·푸시 시 문서 기록 규칙**을 `Agent.md`에 명문화 (개인별 작업·프롬프트는 본인 파일 기록, 팀 공용 핵심 변경은 `Agent.md` 기록)
- **GitHub Actions 자동 업데이트 로그 구축**: `.github/workflows/update-commit-log.yml` 및 `Documentation/업데이트기록.md` 생성 (모든 브랜치 푸시 시 날짜·시간(KST)·작성자·브랜치·커밋 메시지 자동 기록)

---

## 팀원 DB 연결 방법 (요약)
1. `.env.example`을 복사해 `.env` 파일 생성 (Git 추적 제외)
2. 팀 내부 채널에서 공유받은 IP와 비밀번호로 아래 형식 입력:
   ```env
   DATABASE_URL=postgresql://estate_user:<비밀번호>@<중앙_DB_서버_IP>:5432/estate
   ```
3. pgAdmin / DBeaver 접속 시 Host(`<중앙_DB_서버_IP>`), Port(`5432`), Database(`estate`), Username(`estate_user`) 사용

