"""
[매일 오전 09:00 자동 실행] 제주 부동산 중앙 DB 일일 증분 최신화 스크립트
- 수행 작업 (총 소요 약 15~25초):
  1) 실거래가 증분 갱신 : 과거 5개년 데이터는 유지하고, 실거래 신고 기한(30일)·해제 신고 반영 구간인
                        '최근 3개월'만 교체 적재 후 region_monthly_stats 통계 재집계
  2) 동네 이슈 최신화   : 제주 74개 읍·면·동 Google 뉴스 RSS 최신 기사 갱신 (local_issues)
  3) 노후 필지 캐시 갱신: parcels 중 synced_at이 7일 이상 경과한 캐시 필지(최대 20건) 공적장부 재동기화
- 중복 실행 방지:
  --skip-if-ran-today 옵션 사용 시 당일 이미 성공 기록이 있으면 건너뜀 (09:00 트리거 + 부팅 로그온 트리거 병행용)

실행 방법:
  python scripts/06_daily_sync.py                       # 즉시 강제 최신화
  python scripts/06_daily_sync.py --skip-if-ran-today   # 스케줄러 호출용 (오늘 미실행 시에만 동작)
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

from _db import ROOT_DIR, load_env, run_sql

LOG_DIR = ROOT_DIR / "logs"
LOG_FILE = LOG_DIR / "daily_sync.log"
STAMP_FILE = LOG_DIR / ".last_daily_sync_date"
SCRIPTS_DIR = ROOT_DIR / "scripts"


def log(msg: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_step(title: str, cmd: list[str]) -> bool:
    log(f"▶ 시작: {title} ({' '.join(cmd)})")
    proc = subprocess.run(cmd, cwd=str(ROOT_DIR), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode == 0:
        tail = " | ".join(line.strip() for line in proc.stdout.strip().splitlines()[-3:] if line.strip())
        log(f"✔ 완료: {title} -> {tail}")
        return True
    log(f"✖ 실패: {title} (rc={proc.returncode}) -> {proc.stderr.strip() or proc.stdout.strip()}")
    return False


def refresh_stale_parcels(env: dict[str, str], max_count: int = 20) -> None:
    out = run_sql(
        f"""
        SELECT jibun_text
        FROM parcels
        WHERE synced_at IS NULL OR synced_at < NOW() - INTERVAL '7 days'
        ORDER BY synced_at ASC NULLS FIRST
        LIMIT {max_count};
        """,
        env,
    )
    stale_addrs: list[str] = []
    for line in out.splitlines():
        raw = line.strip()
        if not raw or raw.startswith("(") or raw.startswith("---"):
            continue
        txt = raw.strip("()',\"")
        if not txt or txt == "jibun_text" or txt.endswith("rows") or txt.endswith("row"):
            continue
        stale_addrs.append(txt)

    if not stale_addrs:
        log("✔ 노후 필지 캐시 점검: 7일 이상 경과한 필지 없음 (0건)")
        return

    run_step(
        f"노후 필지 공적장부 재동기화 ({len(stale_addrs)}건)",
        [sys.executable, str(SCRIPTS_DIR / "05_warmup_parcels.py"), *stale_addrs],
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-if-ran-today", action="store_true", help="오늘 이미 성공했으면 중복 실행 생략")
    parser.add_argument("--months", type=int, default=3, help="증분 갱신할 최근 개월 수 (기본: 3)")
    args = parser.parse_args()

    today_str = date.today().isoformat()
    if args.skip_if_ran_today and STAMP_FILE.exists():
        last_str = STAMP_FILE.read_text(encoding="utf-8").strip()
        if last_str == today_str:
            log(f"오늘({today_str}) 이미 일일 최신화가 완료되어 건너뜁니다.")
            return

    log("================ ESTATE 중앙 DB 일일 최신화 시작 ================")
    env = load_env()

    ok_tx = run_step(
        f"최근 {args.months}개월 실거래가 증분 갱신 및 통계 집계",
        [sys.executable, str(SCRIPTS_DIR / "03_load_transactions.py"), "--incremental", "--months", str(args.months)],
    )
    run_step(
        "신규 실거래 필지 카카오 위·경도 보강",
        [sys.executable, str(SCRIPTS_DIR / "05c_geocode_tx_parcels.py")],
    )
    ok_news = run_step(
        "제주 74개 읍·면·동 동네 이슈 RSS 갱신",
        [sys.executable, str(SCRIPTS_DIR / "04_load_local_issues.py")],
    )
    refresh_stale_parcels(env)

    if ok_tx and ok_news:
        STAMP_FILE.write_text(today_str, encoding="utf-8")
        log(f"================ 일일 최신화 정상 완료 (기준일: {today_str}) ================")
    else:
        log("================ 일일 최신화 일부 단계 실패 (로그 확인 필요) ================")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
