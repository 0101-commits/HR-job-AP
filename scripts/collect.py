from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
CONFIG_DIR = ROOT / "config"
KST = timezone(timedelta(hours=9))

ROLE_RULES: dict[str, list[str]] = {
    "TA": ["채용", "리크루터", "인재영입", "recruiter", "talent acquisition", "sourcer", "recruiting", "ta"],
    "HRM": ["인사기획", "인사운영", "인사제도", "인사행정", "hrm", "hris", "people ops", "hr generalist", "human resources"],
    "HRD": ["교육", "육성", "리더십개발", "온보딩", "hrd", "l&d", "learning", "leadership development", "training"],
    "CB": ["보상", "평가", "성과관리", "복리후생", "c&b", "compensation", "benefits", "total rewards", "performance"],
    "ER": ["노무", "노사", "노무사", "employee relations", "labor", "labour"],
    "OD": ["조직문화", "조직개발", "조직진단", "컬쳐", "컬처", "od", "culture", "engagement", "organization design"],
    "BP": ["사업부 인사", "hrbp", "people partner", "business partner"],
    "PAY": ["급여", "4대보험", "급여정산", "payroll", "페이롤"],
    "HRC": [
        "hr컨설팅",
        "인사제도 컨설턴트",
        "조직설계",
        "직무분석",
        "human capital",
        "people consulting",
        "people & organization",
        "people and organization",
        "people & change",
        "workforce transformation",
        "hr advisory",
        "job architecture",
    ],
}

# 강신호: 제목에 있으면 제네럴리스트 HR로 확신(high) — "인사 담당자", "HR Manager" 류.
STRONG_HR_SIGNALS = ["인사", "피플", "hr", "people", "human resources", "chro"]
# 약신호: HR 인접이라 버리지 않되 검토 버킷(review)으로 — "총무", 영문 talent/organization 등.
WEAK_HR_SIGNALS = ["총무", "경영지원", "talent", "organization", "workforce", "ga"]
LEAD_SIGNALS = ["팀장", "리더", "총괄", "실장", "그룹장", "파트장", "head of", "head", "director", "principal", "practice lead", "lead", "chro"]
MID_SIGNALS = ["manager", "senior", "시니어", "책임", "수석", "선임"]

CONSULTING_GROUPS = {
    "aon", "mckinsey", "bcg", "bain", "딜로이트", "kpmg", "pwc", "ey",
    "mercer", "korn ferry", "콘페리", "wtw", "올리버와이먼",
}


def keyword_match(text: str, keyword: str) -> bool:
    """짧은 영문 약어(hr, od, ta 등)가 다른 단어 안에서 오탐하지 않게 토큰 경계 매칭."""
    if re.fullmatch(r"[a-z0-9&./+\- ]+", keyword):
        return re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", text) is not None
    if keyword == "리더":  # 「솔리더스」 같은 회사 이름과 「리더십 교육」은 직급이 아니다
        return re.search(r"리더(?!스|십|쉽)", text) is not None
    return keyword in text


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def now_iso() -> str:
    return datetime.now(KST).replace(microsecond=0).isoformat()


def compact_text(*values: Any) -> str:
    return " ".join(str(value or "") for value in values).lower()


def normalize_key(value: str) -> str:
    normalized = re.sub(r"\s+", "", value or "").lower()
    normalized = re.sub(r"[^0-9a-z가-힣]", "", normalized)
    return normalized


# 협회 게시판 제목의 끝말 「○○ 채용 공고」는 직무가 아니라 공고라는 뜻이다. 그대로 두면 투자심사 인턴까지 채용 담당(TA)이 된다.
BOARD_SOURCES = {"kofia", "kvca", "ksa", "khidi"}
BOARD_POSTING_WORDS = re.compile(r"(공개|신규)?채용\s*(재?공고|안내)?(?=\s*($|[(\[]))")
BOARD_NOT_JOB = re.compile(r"채용\s*(현황|결과)|합격자")
# 인공지능 모델의 학습 단계 이름 — 교육(HRD)이 아니다
MODEL_TRAINING = re.compile(r"\b(pre|post|mid)-training\b")


def is_posting(job: dict[str, Any]) -> bool:
    return job.get("source") not in BOARD_SOURCES or not BOARD_NOT_JOB.search(job.get("title") or "")


def classify_job(job: dict[str, Any]) -> dict[str, Any] | None:
    # 직무 판정은 제목·카테고리·부서만 사용 — 본문은 상용구 오탐원
    # (예: "Model Training팀"→HRD, "as an organization"→OD).
    title_text = compact_text(job.get("title"), job.get("category"), job.get("department"))
    title_text = MODEL_TRAINING.sub(" ", title_text)
    if job.get("source") in BOARD_SOURCES:
        title_text = BOARD_POSTING_WORDS.sub(" ", title_text)
    roles = [role for role, keywords in ROLE_RULES.items() if any(keyword_match(title_text, keyword.lower()) for keyword in keywords)]
    strong = any(keyword_match(title_text, signal) for signal in STRONG_HR_SIGNALS)
    weak = any(keyword_match(title_text, signal) for signal in WEAK_HR_SIGNALS)
    if not roles and not strong and not weak:
        return None

    enriched = dict(job)
    enriched["role"] = roles or ["HRM"]
    # 세부직무 키워드 or 제네럴리스트 강신호("인사 담당자", "HR Manager") = high.
    # 약신호(총무·GA 등 HR 인접)만 있으면 review — 사람이 훑는 검토 버킷.
    enriched["hr_confidence"] = "high" if (roles or strong) else "review"
    enriched["grade"] = enriched.get("grade") or infer_grade(title_text)

    # 연차는 본문에도 자주 적혀 있어 제목+본문 전체에서 파싱
    exp_min, exp_max = infer_experience(compact_text(job.get("title"), job.get("description")))
    if enriched.get("exp_min") is None:
        enriched["exp_min"] = exp_min
    if enriched.get("exp_max") is None:
        enriched["exp_max"] = exp_max
    return enriched


def infer_grade(text: str) -> str:
    if any(keyword_match(text, signal) for signal in LEAD_SIGNALS):
        return "lead"
    if any(keyword_match(text, signal) for signal in MID_SIGNALS):
        return "mid"
    return "member"


def infer_experience(text: str) -> tuple[int | None, int | None]:
    range_match = re.search(r"(\d+)\s*(?:-|~|–|to)\s*(\d+)\s*(?:년|years?|yrs?)", text)
    if range_match:
        return int(range_match.group(1)), int(range_match.group(2))

    min_match = re.search(r"(\d+)\s*(?:년|years?|yrs?)\s*(?:이상|\+|over|plus)", text)
    if min_match:
        return int(min_match.group(1)), None

    return None, None


def dedupe_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for job in jobs:
        key = "::".join(
            [
                normalize_key(job.get("company", "")),
                normalize_key(job.get("title", "")),
                str(job.get("deadline") or ""),
            ]
        )
        if key not in merged:
            merged[key] = dict(job)
            continue

        previous = merged[key]
        also_on = set(previous.get("also_on") or [])
        if job.get("source") and job.get("source") != previous.get("source"):
            also_on.add(job["source"])
        also_on.update(job.get("also_on") or [])
        previous["also_on"] = sorted(also_on)

        if previous.get("hr_confidence") == "review" and job.get("hr_confidence") == "high":
            previous.update(job)
            previous["also_on"] = sorted(also_on)

    return sorted(merged.values(), key=lambda item: item.get("first_seen") or "", reverse=True)


def apply_coverage_guard(
    source_id: str,
    previous_jobs: list[dict[str, Any]],
    current_jobs: list[dict[str, Any]],
    previous_coverage: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    previous_count = len(previous_jobs)
    current_count = len(current_jobs)
    history = list((previous_coverage or {}).get("count_history") or [])
    status = "ok"
    note = "갱신 성공"
    retained = current_jobs

    if previous_count and current_count == 0:
        status = "warn"
        note = "0건 감지로 직전값 유지"
        retained = previous_jobs
        current_count = previous_count
    elif previous_count and current_count < previous_count * 0.5:
        status = "warn"
        note = "건수 급감으로 직전값 유지"
        retained = previous_jobs
        current_count = previous_count

    history.append(current_count)
    coverage = {
        "id": source_id,
        "label": (previous_coverage or {}).get("label", source_id),
        "status": status,
        "last_ok": now_iso() if status == "ok" else (previous_coverage or {}).get("last_ok"),
        "current_count": current_count,
        "count_history": history[-10:],
        "suspect_missing": 0,
        "parse_fail_rate": 0,
        "note": note,
    }
    return retained, coverage


def is_web_url(url: Any) -> bool:
    return bool(re.match(r"https?://[^\s/]", str(url or "").strip(), re.IGNORECASE))


def keep_web_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """링크가 http(s) 주소가 아닌 공고만 뺀다 — 한 건 때문에 전체 수집이 멈추지 않게."""
    kept = [job for job in jobs if not job.get("url") or is_web_url(job["url"])]
    if len(kept) != len(jobs):
        print(f"링크 형식이 다른 공고 {len(jobs) - len(kept)}건 제외", file=sys.stderr)
    return kept


def validate_jobs(jobs: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    required = ["id", "source", "url", "title", "company", "role", "first_seen", "hr_confidence"]
    for index, job in enumerate(jobs):
        for field in required:
            if field not in job or job[field] in ("", None, []):
                errors.append(f"jobs[{index}] missing {field}")
        if job.get("hr_confidence") not in {"high", "review"}:
            errors.append(f"jobs[{index}] has invalid hr_confidence")
        if job.get("url") and not is_web_url(job["url"]):
            errors.append(f"jobs[{index}] has invalid url")
    return errors


def refresh_metadata(jobs: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    updated = dict(meta)
    updated.pop("mode", None)  # v2.0 샘플 모드 잔재 제거
    updated["updated_at"] = now_iso()
    updated["total_jobs"] = len(jobs)
    updated["review_jobs"] = sum(1 for job in jobs if job.get("hr_confidence") == "review")
    updated["version"] = "2.1"
    return updated


# ---------------------------------------------------------------------------
# 수집 레이어 — 실제 채용 사이트/API에서 공고 상세 딥링크를 가져온다
# ---------------------------------------------------------------------------

BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def http_get(
    url: str,
    defaults: dict[str, Any],
    accept: str = "application/json",
    user_agent: str | None = None,
) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent or defaults.get("user_agent", "HRJobRadar/2.1"),
            "Accept": accept,
            "Accept-Language": "ko, en;q=0.8",
        },
    )
    # 깃허브 서버에서 국내 사이트로 가는 길은 가끔 시간 초과가 난다. 답을 못 받은 경우만 한 번 더 묻는다
    # (서버가 4xx, 5xx 로 답한 것은 다시 묻지 않는다).
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(request, timeout=defaults.get("timeout_seconds", 20)) as response:
                return response.read()
        except http.client.IncompleteRead as error:
            return error.partial
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == 2:
                raise
            time.sleep(defaults.get("retry_delay_seconds", 5))
    raise AssertionError("unreachable")


def http_get_json(url: str, defaults: dict[str, Any]) -> Any:
    return json.loads(http_get(url, defaults).decode("utf-8"))


def polite_sleep(defaults: dict[str, Any]) -> None:
    time.sleep(defaults.get("request_delay_seconds", 2))


def parse_date(value: Any) -> str | None:
    if not value:
        return None
    text = str(value)
    match = re.search(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})", text)
    if match:
        return f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
    # epoch millis (wanted due_time 등)
    if text.isdigit() and len(text) >= 10:
        try:
            stamp = int(text[:10])
            return datetime.fromtimestamp(stamp, KST).strftime("%Y-%m-%d")
        except (ValueError, OSError):
            return None
    return None


def wanted_years(row: dict[str, Any]) -> dict[str, int]:
    """원티드 목록의 경력 범위. 100 은 「이상」(위쪽 끝 없음)을 뜻하는 값이라 비워 둔다."""
    low, high = row.get("annual_from"), row.get("annual_to")
    years: dict[str, int] = {}
    if isinstance(low, int):
        years["exp_min"] = low
    if isinstance(high, int) and high < 100:
        years["exp_max"] = high
    return years


def collect_wanted(source: dict[str, Any], defaults: dict[str, Any]) -> list[dict[str, Any]]:
    """원티드 v4 — HR 카테고리(tag 517) 전체. 상세 딥링크 = /wd/{id}."""
    jobs: list[dict[str, Any]] = []
    offset = 0
    while offset < 1000:
        payload = http_get_json(
            "https://www.wanted.co.kr/api/v4/jobs"
            f"?country=kr&tag_type_ids=517&limit=100&offset={offset}&job_sort=job.latest_order",
            defaults,
        )
        rows = payload.get("data") or []
        if not rows:
            break
        for row in rows:
            job_id = row.get("id")
            if not job_id:
                continue
            address = row.get("address") or {}
            jobs.append(
                {
                    "id": f"wanted-{job_id}",
                    "source": "wanted",
                    "source_label": "원티드",
                    "url": f"https://www.wanted.co.kr/wd/{job_id}",
                    "title": row.get("position") or "",
                    "company": (row.get("company") or {}).get("name") or "",
                    "location": address.get("location"),
                    "deadline": parse_date(row.get("due_time")),
                    **wanted_years(row),
                }
            )
        offset += 100
        polite_sleep(defaults)
    return jobs


def collect_kakao(source: dict[str, Any], defaults: dict[str, Any]) -> list[dict[str, Any]]:
    """카카오 careers 공개 API — 전 직무 수집 후 후단 분류(recall 우선). 딥링크 = /jobs/{realId}."""
    jobs: list[dict[str, Any]] = []
    page = 1
    while page <= 40:
        payload = http_get_json(
            f"https://careers.kakao.com/public/api/job-list?part=&company=&keyword=&page={page}",
            defaults,
        )
        rows = payload.get("jobList") or []
        if not rows:
            break
        for row in rows:
            real_id = row.get("realId")
            if not real_id:
                continue
            company = row.get("companyNm") or row.get("company") or "카카오"
            jobs.append(
                {
                    "id": f"kakao-{real_id}",
                    "source": "kakao",
                    "source_label": "카카오 careers",
                    "url": f"https://careers.kakao.com/jobs/{real_id}",
                    "title": row.get("jobOfferTitle") or "",
                    "company": company,
                    "company_group": "카카오",
                    "description": re.sub(r"<[^>]+>", " ", row.get("introduction") or "")[:300],
                    "deadline": parse_date(row.get("endDate")),
                }
            )
        total_page = payload.get("totalPage") or payload.get("totalPages")
        if total_page and page >= int(total_page):
            break
        page += 1
        polite_sleep(defaults)
    return jobs


def collect_aon(source: dict[str, Any], defaults: dict[str, Any]) -> list[dict[str, Any]]:
    """Aon — iCIMS/Jibe 공개 JSON. 서울 오피스 전 공고 수집 후 후단 분류."""
    jobs: list[dict[str, Any]] = []
    page = 1
    while page <= 10:
        payload = http_get_json(
            f"https://jobs.aon.com/api/jobs?location=Seoul%2C%20South%20Korea&page={page}",
            defaults,
        )
        rows = payload.get("jobs") or []
        if not rows:
            break
        for row in rows:
            data = row.get("data") or {}
            slug = data.get("slug") or data.get("req_id")
            url = (data.get("meta_data") or {}).get("canonical_url") or (
                f"https://jobs.aon.com/jobs/{slug}" if slug else None
            )
            if not slug or not url:
                continue
            jobs.append(
                {
                    "id": f"aon-{slug}",
                    "source": "aon",
                    "source_label": "Aon (Jibe)",
                    "url": url,
                    "title": data.get("title") or "",
                    "company": "Aon Korea",
                    "company_group": "Aon",
                    "location": data.get("city") or "서울",
                    "category": data.get("category") or "",
                    "description": re.sub(r"<[^>]+>", " ", data.get("description") or "")[:300],
                }
            )
        total = payload.get("totalCount") or 0
        if len(jobs) >= int(total):
            break
        page += 1
        polite_sleep(defaults)
    return jobs


def error_text(error: Exception, source: dict[str, Any]) -> str:
    """공개 파일과 로그에 적을 오류 문구 — 접속 키는 가린다."""
    text = str(error)
    key = os.environ.get(source.get("secret", "SARAMIN_API_KEY"), "").strip()
    if key:
        for value in (key, urllib.parse.quote(key, safe="")):
            text = text.replace(value, "***")
    return re.sub(r"(access-key=)[^&\s'\"]+", r"\1***", text)


def collect_saramin(source: dict[str, Any], defaults: dict[str, Any]) -> list[dict[str, Any]]:
    """사람인 오픈 API 안전망 — Secrets에 SARAMIN_API_KEY 있을 때만 동작."""
    api_key = os.environ.get(source.get("secret", "SARAMIN_API_KEY"), "").strip()
    if not api_key:
        raise RuntimeError("SARAMIN_API_KEY 미설정 — 안전망 비활성")

    jobs: list[dict[str, Any]] = []
    payload = http_get_json(
        "https://oapi.saramin.co.kr/job-search"
        f"?access-key={api_key}&keywords=%EC%9D%B8%EC%82%AC&count=110"
        "&fields=posting-date+expiration-date",
        defaults,
    )
    for row in ((payload.get("jobs") or {}).get("job") or []):
        job_id = row.get("id")
        position = row.get("position") or {}
        company = ((row.get("company") or {}).get("detail") or {}).get("name") or ""
        if not job_id or not row.get("url"):
            continue
        jobs.append(
            {
                "id": f"saramin-{job_id}",
                "source": "saramin",
                "source_label": "사람인",
                "url": row.get("url"),
                "title": (position.get("title") or ""),
                "company": company,
                "location": ((position.get("location") or {}).get("name") or "").split(",")[0] or None,
                "category": ((position.get("job-mid-code") or {}).get("name") or ""),
                "deadline": parse_date(row.get("expiration-date")),
            }
        )
    return jobs


def collect_board_list(
    source: dict[str, Any],
    defaults: dict[str, Any],
    url: str,
    parse_row: Callable[[str], dict[str, Any] | None],
    base_url: str | None = None,
) -> list[dict[str, Any]]:
    """협회·협단체 채용게시판 공용 HTML 수집기.

    parse_row는 tr 태그 본문을 받아 {id, title, deadline} 를 돌려주는 파서.
    """
    text = http_get(url, defaults, accept="text/html", user_agent=BROWSER_UA).decode("utf-8", errors="ignore")
    jobs: list[dict[str, Any]] = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.DOTALL | re.IGNORECASE):
        parsed = parse_row(row)
        if not parsed:
            continue
        job_id = parsed["id"]
        href = parsed.get("href", "")
        if href and base_url:
            if href.startswith("/"):
                href = base_url.rstrip("/") + href
            elif not href.startswith("http"):
                href = base_url.rstrip("/") + "/" + href
        jobs.append(
            {
                "id": f"{source['id']}-{job_id}",
                "source": source["id"],
                "source_label": source.get("label", source["id"]),
                "url": href or url,
                "title": parsed["title"],
                "company": parsed.get("company") or source.get("label", source["id"]),
                "deadline": parsed.get("deadline"),
            }
        )
    return jobs


def collect_kvca(source: dict[str, Any], defaults: dict[str, Any]) -> list[dict[str, Any]]:
    """한국벤처캐피탈협회 채용공고 — 회원사(VC/투자사) 공고 게시판."""

    def parse_row(row: str) -> dict[str, Any] | None:
        match = re.search(r'listbody\.html[^"\']*po_no=(\d+)', row)
        if not match:
            return None
        no = match.group(1)
        title_match = re.search(
            r'<a href="[^"]*listbody\.html[^"]*"[^>]*>(.*?)</a>', row, re.DOTALL | re.IGNORECASE
        )
        title = ""
        if title_match:
            title = re.sub(r"<[^>]+>", "", title_match.group(1)).strip()
            title = title.replace("\r", "").replace("\n", " ").replace("\t", "")
        return {
            "id": no,
            "href": f"https://www.kvca.or.kr/Program/user_board/listbody.html?a_gb=board&a_cd=7&a_item=0&sm=3_2&keyfield=&key=&page=1&type=R&po_no={no}",
            "title": title,
        }

    return collect_board_list(
        source,
        defaults,
        "https://www.kvca.or.kr/Program/user_board/list.html?a_gb=board&a_cd=7&a_item=0&sm=3_2",
        parse_row,
    )


def collect_ksa(source: dict[str, Any], defaults: dict[str, Any]) -> list[dict[str, Any]]:
    """한국표준협회 채용정보 게시판 (K2Web)."""

    def parse_row(row: str) -> dict[str, Any] | None:
        match = re.search(r"/(\d+)/artclView\.do", row)
        if not match:
            return None
        artcl = match.group(1)
        title_match = re.search(r'<a[^>]*artclView\.do[^>]*>(.*?)</a>', row, re.DOTALL | re.IGNORECASE)
        title = ""
        if title_match:
            title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", title_match.group(1))).strip()
        return {
            "id": artcl,
            "href": f"/bbs/ksa_kr/757/{artcl}/artclView.do",
            "title": title,
        }

    return collect_board_list(
        source,
        defaults,
        "https://www.ksa.or.kr/ksa_kr/7013/subview.do",
        parse_row,
        base_url="https://www.ksa.or.kr",
    )


def collect_khidi(source: dict[str, Any], defaults: dict[str, Any]) -> list[dict[str, Any]]:
    """한국보건산업진흥원 채용공고 — 접수기간 종료일을 마감일로 사용."""

    def parse_row(row: str) -> dict[str, Any] | None:
        match = re.search(r'no1=(\d+)&linkId=(\d+)', row)
        if not match:
            return None
        no, link_id = match.group(1), match.group(2)
        title_match = re.search(r'<a[^>]*title="([^"]*)"', row, re.DOTALL | re.IGNORECASE)
        title = title_match.group(1).strip() if title_match else ""
        tds = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", td)).strip() for td in re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL | re.IGNORECASE)]
        deadline = None
        if len(tds) >= 4:
            period = tds[3]
            end_match = re.search(r"~[^0-9]*(\d{4}-\d{2}-\d{2})", period)
            deadline = end_match.group(1) if end_match else None
        return {
            "id": f"{no}-{link_id}",
            "href": f"/board/view?pageNum=1&rowCnt=10&no1={no}&linkId={link_id}&menuId=MENU00109",
            "title": title,
            "deadline": deadline,
        }

    return collect_board_list(
        source,
        defaults,
        "https://www.khidi.or.kr/board?menuId=MENU00109",
        parse_row,
        base_url="https://www.khidi.or.kr",
    )


def deadline_from_title(title: str, posted: str | None) -> str | None:
    """제목의 「(~1/12)」 꼴 마감일. 연도는 게시일 기준이고, 게시일보다 앞이면 이듬해로 본다."""
    match = re.search(r"~\s*(\d{1,2})\s*[/.]\s*(\d{1,2})(?!\d)", title)
    if not match or not posted:
        return None
    base = datetime.strptime(posted, "%Y-%m-%d")
    for year in (base.year, base.year + 1):
        try:
            deadline = datetime(year, int(match.group(1)), int(match.group(2)))
        except ValueError:
            continue
        if deadline >= base:
            return deadline.strftime("%Y-%m-%d")
    return None


def collect_kofia(source: dict[str, Any], defaults: dict[str, Any]) -> list[dict[str, Any]]:
    """금융투자협회(KOFIA) 채용게시판 수집기"""
    url = "https://www.kofia.or.kr/brd/m_96/list.do"
    text = http_get(url, defaults, accept="text/html", user_agent=BROWSER_UA).decode("utf-8", errors="ignore")

    jobs: list[dict[str, Any]] = []
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', text, re.DOTALL | re.IGNORECASE):
        seq_match = re.search(r'view\.do\?seq=(\d+)', row)
        if not seq_match:
            continue
        seq = seq_match.group(1)

        title_match = re.search(r'<a href="[^"]*view\.do\?seq=\d+[^>]*>(.*?)</a>', row, re.DOTALL | re.IGNORECASE)
        title = ""
        if title_match:
            title = re.sub(r'<[^>]+>', '', title_match.group(1)).strip()
            title = title.replace('\r', '').replace('\n', ' ').replace('\t', '')

        tds = re.findall(r'<td[^>]*>(.*?)</td>', row, re.DOTALL | re.IGNORECASE)
        company = ""
        if len(tds) >= 2:
            company = re.sub(r'<[^>]+>', '', tds[1]).strip()

        # 목록의 날짜 칸은 게시일이다. 마감일로 쓰면 다음 날 전부 지난 공고로 빠진다.
        posted_match = re.search(r'<td class="num">(\d{4}-\d{2}-\d{2})</td>', row, re.IGNORECASE)
        posted = posted_match.group(1) if posted_match else None

        if title and seq:
            jobs.append({
                "id": f"kofia-{seq}",
                "source": "kofia",
                "source_label": "금융투자협회",
                "url": f"https://www.kofia.or.kr/brd/m_96/view.do?seq={seq}",
                "title": title,
                "company": company,
                "deadline": deadline_from_title(title, posted),
            })
    return jobs


COLLECTORS: dict[str, Callable[[dict[str, Any], dict[str, Any]], list[dict[str, Any]]]] = {
    "wanted_v4": collect_wanted,
    "kakao_api": collect_kakao,
    "jibe_json": collect_aon,
    "saramin_api": collect_saramin,
    "kofia": collect_kofia,
    "kvca": collect_kvca,
    "ksa_board": collect_ksa,
    "khidi": collect_khidi,
}


def apply_company_group(job: dict[str, Any], groups: dict[str, str]) -> dict[str, Any]:
    if not job.get("company_group"):
        name = (job.get("company") or "").strip()
        group = groups.get(name) or groups.get(re.sub(r"\s*\([^)]*\)\s*$", "", name))
        if group:
            job["company_group"] = group

    # 기업구분: 컨설팅·외국계 / 대기업(공정위 대기업집단 매핑) / 모름(None)
    group_lower = (job.get("company_group") or "").lower()
    if group_lower in CONSULTING_GROUPS:
        job["company_type"] = "consulting"
    elif job.get("company_group"):
        job["company_type"] = "enterprise"
    else:
        job["company_type"] = None  # 모르는 회사를 중소기업이라고 적지 않는다
    return job


def drop_expired(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    today = datetime.now(KST).strftime("%Y-%m-%d")
    return [job for job in jobs if not job.get("deadline") or job["deadline"] >= today]


def collect_all() -> int:
    jobs_path = DATA_DIR / "jobs.json"
    coverage_path = DATA_DIR / "coverage.json"
    meta_path = DATA_DIR / "meta.json"
    registry = load_json(CONFIG_DIR / "registry.json", {})

    defaults = registry.get("defaults", {})
    groups = registry.get("company_groups", {})
    previous_jobs: list[dict[str, Any]] = keep_web_jobs(load_json(jobs_path, []))
    previous_coverage = {row.get("id"): row for row in load_json(coverage_path, {}).get("sources", [])}
    first_seen_by_id = {job["id"]: job.get("first_seen") for job in previous_jobs if job.get("id")}
    previous_by_source: dict[str, list[dict[str, Any]]] = {}
    for job in previous_jobs:
        previous_by_source.setdefault(job.get("source", ""), []).append(job)

    all_jobs: list[dict[str, Any]] = []
    coverage_rows: list[dict[str, Any]] = []
    failures: list[str] = []

    for source in registry.get("sources", []):
        source_id = source.get("id", "")
        label = source.get("label", source_id)
        prev_cov = previous_coverage.get(source_id) or {"label": label}
        prev_cov["label"] = label

        if not source.get("enabled"):
            coverage_rows.append(
                {
                    "id": source_id,
                    "label": label,
                    "status": "info",
                    "last_ok": prev_cov.get("last_ok"),
                    "current_count": 0,
                    "count_history": prev_cov.get("count_history", []),
                    "suspect_missing": 0,
                    "parse_fail_rate": 0,
                    "note": source.get("note") or "수집기 예정 (비활성)",
                }
            )
            continue

        collector = COLLECTORS.get(source.get("collector", ""))
        prev_source_jobs = previous_by_source.get(source_id, [])
        if not source.get("hr_scope"):
            # 분류 규칙이 바뀌어 이제 HR 이 아닌 공고는 「직전값 유지」로도 남기지 않는다
            prev_source_jobs = [job for job in prev_source_jobs if classify_job(job)]

        if collector is None:
            coverage_rows.append(
                {
                    "id": source_id, "label": label, "status": "fail",
                    "last_ok": prev_cov.get("last_ok"), "current_count": len(prev_source_jobs),
                    "count_history": prev_cov.get("count_history", []),
                    "suspect_missing": 0, "parse_fail_rate": 0,
                    "note": f"수집기 미구현: {source.get('collector')}",
                }
            )
            all_jobs.extend(prev_source_jobs)
            continue

        try:
            raw_jobs = keep_web_jobs(collector(source, defaults))
            classified: list[dict[str, Any]] = []
            for raw in filter(is_posting, raw_jobs):
                enriched = classify_job(raw)
                if enriched is None:
                    if not source.get("hr_scope"):
                        continue
                    # 소스 피드 자체가 HR 카테고리(예: 원티드 tag 517)면 버리지 않고
                    # 검토 버킷으로 보존 — 누락 제로 원칙.
                    enriched = dict(raw)
                    enriched["role"] = ["HRM"]
                    enriched["hr_confidence"] = "review"
                    enriched["grade"] = infer_grade(compact_text(raw.get("title")))
                enriched.pop("category", None)
                enriched["first_seen"] = first_seen_by_id.get(enriched["id"]) or now_iso()
                classified.append(apply_company_group(enriched, groups))
            retained, coverage = apply_coverage_guard(source_id, prev_source_jobs, classified, prev_cov)
            coverage["label"] = label
            coverage_rows.append(coverage)
            all_jobs.extend(retained)
            print(f"[{source_id}] raw={len(raw_jobs)} hr={len(classified)} -> {coverage['status']}")
        except Exception as error:  # noqa: BLE001 — 소스 하나의 실패가 전체를 죽이면 안 됨
            message = error_text(error, source)
            failures.append(f"{source_id}: {message}")
            coverage_rows.append(
                {
                    "id": source_id, "label": label, "status": "fail",
                    "last_ok": prev_cov.get("last_ok"),
                    "current_count": len(prev_source_jobs),
                    "count_history": prev_cov.get("count_history", []),
                    "suspect_missing": 0, "parse_fail_rate": 0,
                    "note": f"수집 실패 — 직전값 유지: {message[:80]}",
                }
            )
            all_jobs.extend(prev_source_jobs)

    # 가드로 직전값이 유지된 공고도 최신 그룹·기업구분을 갖도록 병합 후 일괄 적용
    merged = [apply_company_group(job, groups) for job in drop_expired(dedupe_jobs(all_jobs))]
    errors = validate_jobs(merged)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1

    write_json(jobs_path, merged)
    write_json(meta_path, refresh_metadata(merged, load_json(meta_path, {})))
    write_json(coverage_path, {"updated_at": now_iso(), "sources": coverage_rows})

    print(f"collected {len(merged)} HR jobs from {sum(1 for row in coverage_rows if row['status'] == 'ok')} sources")
    if failures:
        print("failures: " + "; ".join(failures), file=sys.stderr)
    return 0


def run(check_only: bool) -> int:
    jobs_path = DATA_DIR / "jobs.json"
    coverage_path = DATA_DIR / "coverage.json"
    meta_path = DATA_DIR / "meta.json"
    registry_path = CONFIG_DIR / "registry.json"

    jobs = load_json(jobs_path, [])
    coverage = load_json(coverage_path, {"sources": []})
    meta = load_json(meta_path, {})
    registry = load_json(registry_path, {})

    errors = validate_jobs(jobs)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1

    deduped = dedupe_jobs(jobs)
    if len(deduped) != len(jobs):
        jobs = deduped
        if not check_only:
            write_json(jobs_path, jobs)

    if not registry.get("sources"):
        print("registry has no sources", file=sys.stderr)
        return 1

    if not check_only:
        write_json(meta_path, refresh_metadata(jobs, meta))
        coverage["updated_at"] = now_iso()
        write_json(coverage_path, coverage)

    print(f"validated {len(jobs)} jobs, {len(coverage.get('sources', []))} coverage sources")
    return 0


def check_stale(now: datetime | None = None) -> int:
    """registry 의 stale_hours 를 넘겨 못 받은 소스가 있으면 1. 자료를 저장한 뒤에 불러, 실행이 실패로 남고 메일이 온다."""
    now = now or datetime.now(KST)
    coverage = {row.get("id"): row for row in load_json(DATA_DIR / "coverage.json", {}).get("sources", [])}
    stale = []
    for source in load_json(CONFIG_DIR / "registry.json", {}).get("sources", []):
        hours = source.get("stale_hours")
        if not source.get("enabled") or not hours:
            continue
        last_ok = (coverage.get(source["id"]) or {}).get("last_ok")
        if not last_ok or (now - datetime.fromisoformat(last_ok)).total_seconds() > hours * 3600:
            stale.append(f"{source.get('label', source['id'])}: 마지막 수집 {last_ok or '없음'}")
    for line in stale:
        print(f"::error::오래된 목록을 보여 주고 있습니다. {line}")
    return 1 if stale else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="HR job radar — collect and validate data")
    parser.add_argument("--check", action="store_true", help="validate without writing")
    parser.add_argument("--collect", action="store_true", help="run real collectors against live sources")
    parser.add_argument("--stale", action="store_true", help="fail when a key source has not been collected for too long")
    args = parser.parse_args()
    if args.stale:
        return check_stale()
    if args.collect:
        return collect_all()
    return run(check_only=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
