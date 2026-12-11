"""
공통 DB 연결 · .env 로더 · 제주 주소(일반/산 필지) PNU 변환 유틸리티.

외부 패키지(psycopg/psycopg2)가 설치된 가상환경에서는 드라이버를 우선 사용하고,
패키지 설치 전 환경에서도 PostgreSQL psql CLI 폴백으로 즉시 실행 가능합니다.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT_DIR / ".env"
DEFAULT_WIN_PSQL = Path(r"C:\Program Files\PostgreSQL\18\bin\psql.exe")


def load_env(env_path: Path = ENV_PATH) -> dict[str, str]:
    """루트 .env 파일을 읽어 dict로 반환합니다 (외부 python-dotenv 불필요)."""
    result: dict[str, str] = {}
    if env_path.exists():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip().lstrip("\ufeff")
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            result[k.strip()] = v.strip().strip('"').strip("'")
    for k, v in os.environ.items():
        if k not in result:
            result[k] = v
    return result


def sql_literal(val: object) -> str:
    """SQL 스크립트 생성용 안전한 리터럴 변환."""
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, (int, float)):
        return str(val)
    s = str(val).replace("'", "''")
    return f"'{s}'"


def _find_psql() -> str:
    found = shutil.which("psql")
    if found:
        return found
    if DEFAULT_WIN_PSQL.exists():
        return str(DEFAULT_WIN_PSQL)
    raise RuntimeError(
        "psql 실행 파일을 찾을 수 없습니다. psycopg 패키지를 설치하거나 PostgreSQL bin 경로를 PATH에 추가해 주세요."
    )


def run_sql(sql: str, env_map: dict[str, str] | None = None) -> str:
    """
    DATABASE_URL 기준으로 SQL(다중 문장 가능)을 실행하고 결과 문자열을 반환합니다.
    psycopg(v3) -> psycopg2 -> psql CLI 순으로 자동 선택합니다.
    """
    env = env_map or load_env()
    db_url = env.get("DATABASE_URL", "").strip()
    if not db_url:
        raise RuntimeError(".env 파일에 DATABASE_URL이 설정되어 있지 않습니다.")

    # 1) psycopg (v3)
    try:
        import psycopg  # type: ignore

        with psycopg.connect(db_url) as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
                try:
                    rows = cur.fetchall()
                    conn.commit()
                    return "\n".join(str(r) for r in rows)
                except Exception:
                    conn.commit()
                    return "OK"
    except ImportError:
        pass

    # 2) psycopg2
    try:
        import psycopg2  # type: ignore

        with psycopg2.connect(db_url) as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
                try:
                    rows = cur.fetchall()
                    conn.commit()
                    return "\n".join(str(r) for r in rows)
                except Exception:
                    conn.commit()
                    return "OK"
    except ImportError:
        pass

    # 3) psql CLI fallback (무설치 즉시 실행 지원)
    psql_bin = _find_psql()
    u = urllib.parse.urlparse(db_url)
    host = u.hostname or "localhost"
    port = str(u.port or 5432)
    user = urllib.parse.unquote(u.username or "estate_user")
    password = urllib.parse.unquote(u.password or "")
    dbname = (u.path or "/estate").lstrip("/") or "estate"

    proc_env = os.environ.copy()
    proc_env["PGPASSWORD"] = password
    proc_env["PGCLIENTENCODING"] = "UTF8"

    with tempfile.NamedTemporaryFile("w", suffix=".sql", encoding="utf-8", delete=False) as tf:
        tf.write(sql)
        tmp_path = Path(tf.name)

    try:
        proc = subprocess.run(
            [psql_bin, "-h", host, "-p", port, "-U", user, "-d", dbname, "-X", "-v", "ON_ERROR_STOP=1", "-f", str(tmp_path)],
            env=proc_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            raise RuntimeError(f"SQL 실행 실패 (rc={proc.returncode}):\n{proc.stderr.strip()}")
        return proc.stdout.strip()
    finally:
        tmp_path.unlink(missing_ok=True)


@dataclass(frozen=True)
class ParcelCodes:
    bjd_code: str        # 10자리 법정동코드
    is_mountain: bool    # 산(임야) 여부
    bun: str             # 4자리 zero-fill 본번
    ji: str              # 4자리 zero-fill 부번
    pnu: str             # 19자리 PNU (일반='1', 산='2')
    molit_plat_gb: str   # 건축물대장 platGbCd (일반='0', 산='1')
    rtms_jibun: str      # 실거래가 지번 표기 (일반='123-4', 산='산123-4')


def build_parcel_codes(
    bjd_code: str,
    main_no: str | int,
    sub_no: str | int | None = None,
    *,
    kakao_mountain_yn: str | None = None,
    raw_jibun: str | None = None,
) -> ParcelCodes:
    """
    프로젝트 확정 주소 파싱 및 외부 API 대지구분 매핑 규칙 구현:
    1) mountain_yn == 'Y' 또는 원천 지번이 '산'/'임'으로 시작하면 산 필지 판별
    2) 본번/부번은 '산'/'임' 접두사 및 공백 제거 후 4자리 zero-fill (부번 없으면 '0000')
    3) PNU 대지구분: 일반='1' / 산='2'
    4) 건축물대장 platGbCd: 일반='0' / 산='1'
    5) 실거래가 지번: 일반='123-4' / 산='산123-4' (부번 0이면 '-4' 생략)
    """
    if len(bjd_code) != 10 or not bjd_code.isdigit():
        raise ValueError(f"법정동코드는 10자리 숫자여야 합니다: {bjd_code!r}")

    raw_trim = (raw_jibun or "").strip()
    is_mtn = (str(kakao_mountain_yn or "").upper() == "Y") or raw_trim.startswith(("산", "임"))

    clean_main = re.sub(r"^[산임\s]+", "", str(main_no or "").strip())
    clean_sub = re.sub(r"^[산임\s]+", "", str(sub_no or "").strip())

    bun_int = int(clean_main) if clean_main.isdigit() else 0
    ji_int = int(clean_sub) if clean_sub.isdigit() else 0

    bun = str(bun_int).zfill(4)
    ji = str(ji_int).zfill(4)

    pnu_gb = "2" if is_mtn else "1"
    molit_gb = "1" if is_mtn else "0"
    pnu = f"{bjd_code}{pnu_gb}{bun}{ji}"

    num_part = f"{bun_int}-{ji_int}" if ji_int > 0 else f"{bun_int}"
    rtms_jibun = f"산{num_part}" if is_mtn else num_part

    return ParcelCodes(
        bjd_code=bjd_code,
        is_mountain=is_mtn,
        bun=bun,
        ji=ji,
        pnu=pnu,
        molit_plat_gb=molit_gb,
        rtms_jibun=rtms_jibun,
    )
