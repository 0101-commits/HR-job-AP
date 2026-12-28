import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import collect
from collect import apply_coverage_guard, classify_job, dedupe_jobs, validate_jobs

ROOT = Path(__file__).resolve().parents[1]
BAD_URL = "javascript:void(0)"


class ClassifierTests(unittest.TestCase):
    def test_korean_compensation_role(self):
        job = {
            "title": "보상기획 팀장",
            "description": "성과관리와 복리후생 제도를 담당합니다.",
        }
        classified = classify_job(job)
        self.assertIsNotNone(classified)
        self.assertIn("CB", classified["role"])
        self.assertEqual(classified["grade"], "lead")
        self.assertEqual(classified["hr_confidence"], "high")

    def test_english_hr_consulting_role(self):
        job = {
            "title": "Human Capital Consultant",
            "description": "Workforce transformation and job architecture projects",
        }
        classified = classify_job(job)
        self.assertIsNotNone(classified)
        self.assertIn("HRC", classified["role"])

    def test_non_hr_job_is_rejected(self):
        job = {
            "title": "Backend Engineer",
            "description": "Python API development",
        }
        self.assertIsNone(classify_job(job))

    def test_board_boilerplate_is_not_recruiter_role(self):
        for title in ("심사역(신입) 채용", "투자팀 채용공고", "관리팀 채용 공고(재공고)", "정규직원 공개채용"):
            self.assertIsNone(collect.classify_job({"source": "kvca", "title": title}), title)
        self.assertEqual(collect.classify_job({"source": "kvca", "title": "채용담당자 채용 공고"})["role"], ["TA"])
        self.assertEqual(collect.classify_job({"source": "wanted", "title": "HR 채용"})["role"], ["TA"])
        self.assertFalse(collect.is_posting({"source": "ksa", "title": "신규채용 친인척 채용 현황"}))
        self.assertIsNone(collect.classify_job({"source": "kakao", "title": "LLM Research Engineer (Post-training)"}))

    def test_stale_source_fails_the_run(self):
        registry = {"sources": [{"id": "wanted", "enabled": True, "stale_hours": 24}, {"id": "kofia", "enabled": True}]}
        coverage = {"sources": [{"id": "wanted", "last_ok": "2026-12-28T00:00:00+09:00"}, {"id": "kofia"}]}
        with mock.patch.object(collect, "load_json", side_effect=lambda p, d: registry if p.name == "registry.json" else coverage):
            at = collect.datetime.fromisoformat
            self.assertEqual(collect.check_stale(at("2026-12-28T23:00:00+09:00")), 0)
            self.assertEqual(collect.check_stale(at("2026-12-29T01:00:00+09:00")), 1)

    def test_dedupe_merges_parallel_sources(self):
        jobs = [
            {"title": "HRBP 담당", "company": "LG전자", "deadline": "2026-08-30", "source": "lg"},
            {"title": "HRBP 담당", "company": "LG전자", "deadline": "2026-08-30", "source": "wanted"},
        ]
        merged = dedupe_jobs(jobs)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["also_on"], ["wanted"])

    def test_kofia_posted_date_is_not_deadline(self):
        row = (
            '<tr><td class="first num">1</td><td>유안타증권</td>'
            '<td><a href="./view.do?seq=7&srchFr=">{title}</a></td><td class="num">2026-12-28</td></tr>'
        )
        html = row.format(title="신탁솔루션팀 채용(~1/12)") + row.format(title="채용 공고")
        with mock.patch.object(collect, "http_get", return_value=html.encode("utf-8")):
            jobs = collect.collect_kofia({"id": "kofia"}, {})
        self.assertEqual([job["deadline"] for job in jobs], ["2027-01-12", None])
        self.assertEqual(jobs[0]["company"], "유안타증권")

    def test_deadline_from_title(self):
        self.assertEqual(collect.deadline_from_title("채용(~12/30)", "2026-12-28"), "2026-12-30")
        self.assertEqual(collect.deadline_from_title("채용(~1/10 : 기간연장)", "2026-12-28"), "2027-01-10")
        self.assertIsNone(collect.deadline_from_title("채용(~13/40)", "2026-12-28"))
        self.assertIsNone(collect.deadline_from_title("채용 공고", "2026-12-28"))

    def test_timeout_is_retried_once(self):
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = b"ok"
        with mock.patch.object(collect.time, "sleep"), mock.patch.object(
            collect.urllib.request, "urlopen", side_effect=[TimeoutError("timed out"), answer]
        ) as opened:
            self.assertEqual(collect.http_get("https://example.com", {}), b"ok")
        self.assertEqual(opened.call_count, 2)

    def test_http_error_is_not_retried(self):
        error = collect.urllib.error.HTTPError("https://example.com", 404, "x", {}, None)
        with mock.patch.object(collect.urllib.request, "urlopen", side_effect=error) as opened:
            with self.assertRaises(collect.urllib.error.HTTPError):
                collect.http_get("https://example.com", {})
        self.assertEqual(opened.call_count, 1)

    def test_coverage_guard_retains_previous_on_zero(self):
        previous = [{"id": "a"}, {"id": "b"}]
        retained, coverage = apply_coverage_guard("sk", previous, [])
        self.assertEqual(retained, previous)
        self.assertEqual(coverage["status"], "warn")
        self.assertEqual(coverage["current_count"], 2)

    def test_validate_rejects_non_web_url(self):
        job = {
            "id": "a-1", "source": "a", "url": "https://example.com/1", "title": "인사", "company": "가",
            "role": ["HRM"], "first_seen": "2026-01-01", "hr_confidence": "high",
        }
        self.assertEqual(validate_jobs([job]), [])
        self.assertEqual(validate_jobs([{**job, "url": BAD_URL}]), ["jobs[0] has invalid url"])


class CollectTests(unittest.TestCase):
    """수집 전체를 임시 폴더에서 돌린다(통신 없음)."""

    def run_collect(self, collector, env=None, previous=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = {"id": "x", "label": "시험", "enabled": True, "collector": "x"}
            (root / "registry.json").write_text(json.dumps({"sources": [source]}), encoding="utf-8")
            (root / "jobs.json").write_text(json.dumps(previous or []), encoding="utf-8")
            log = io.StringIO()
            with mock.patch.object(collect, "DATA_DIR", root), mock.patch.object(collect, "CONFIG_DIR", root), \
                    mock.patch.dict(collect.COLLECTORS, {"x": collector}), mock.patch.dict(os.environ, env or {}), \
                    contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                code = collect.collect_all()
            jobs = json.loads((root / "jobs.json").read_text(encoding="utf-8"))
            coverage = root / "coverage.json"
            return code, jobs, coverage.read_text(encoding="utf-8") if coverage.exists() else "", log.getvalue()

    def test_only_the_job_with_bad_url_is_dropped(self):
        def row(number, url):
            return {"id": f"x-{number}", "source": "x", "url": url, "title": f"인사 담당 {number}", "company": "가"}

        rows = [row(1, "https://example.com/1"), row(2, BAD_URL), row(3, "http://example.com/3")]
        code, jobs, _, _ = self.run_collect(lambda source, defaults: rows)
        self.assertEqual(code, 0)
        self.assertEqual([job["id"] for job in jobs], ["x-1", "x-3"])

    def test_stored_job_with_bad_url_is_dropped(self):
        def stored(number, url):
            return {
                "id": f"x-{number}", "source": "x", "url": url, "title": f"인사 담당 {number}", "company": "가",
                "role": ["HRM"], "first_seen": "2026-01-01", "hr_confidence": "high",
            }

        def broken(source, defaults):
            raise ValueError("stopped")

        # 수집에 실패해 직전 공고를 이어 쓸 때도 링크 형식을 본다
        code, jobs, _, _ = self.run_collect(
            broken, previous=[stored(1, "https://example.com/1"), stored(2, BAD_URL)]
        )
        self.assertEqual(code, 0)
        self.assertEqual([job["id"] for job in jobs], ["x-1"])

    def test_error_text_hides_key(self):
        key = "dummy" + "+/" + "k" * 12

        # 키 끝의 줄바꿈까지 들어 있어도 오류 문구 · 로그 · 공개 파일에 키가 없어야 한다
        for env_key in (key, key + "\n"):
            def broken(source, defaults):
                raise ValueError(f"bad '/job-search?access-key={env_key!r}&x=1' {key} dummy%2B%2F{'k' * 12}")

            code, _, coverage, log = self.run_collect(broken, env={"SARAMIN_API_KEY": env_key})
            self.assertEqual(code, 0)
            self.assertIn("***", coverage)
            for text in (coverage, log):
                self.assertNotIn("k" * 4, text)

    def test_saramin_key_is_stripped(self):
        seen = []
        with mock.patch.dict(os.environ, {"SARAMIN_API_KEY": "abc\n"}), \
                mock.patch.object(collect, "http_get_json", lambda url, defaults: seen.append(url) or {}):
            collect.collect_saramin({}, {})
        self.assertIn("access-key=abc&", seen[0])


class PageTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node 없음")
    def test_page_links_only_open_web_urls(self):
        script = (ROOT / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertNotRegex(script, r"escapeHtml\(job\.url\)|window\.open\(job\.url")
        function = re.search(r"function safeUrl\(.*?\n}\n", script, re.S).group(0)
        values = ["https://example.com/a?b=1", "http://example.com/", BAD_URL, " JavaScript:void(0)", "data:text/html,x", "", None]
        out = subprocess.run(
            ["node", "-e", f"{function}console.log(JSON.stringify({json.dumps(values)}.map(safeUrl)))"],
            capture_output=True, text=True, check=True,
        ).stdout
        self.assertEqual(json.loads(out), ["https://example.com/a?b=1", "http://example.com/", "#", "#", "#", "#", "#"])

    def test_page_allows_only_own_scripts(self):
        page = (ROOT / "index.html").read_text(encoding="utf-8")
        policy = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', page).group(1)
        self.assertIn("script-src 'self';", policy)
        self.assertIn("object-src 'none'", policy)
        self.assertNotRegex(page, r"<script(?![^>]*\bsrc=)|\son[a-z]+=|https?://")


class CompanyAndCareerTest(unittest.TestCase):
    def test_leader_only_as_job_level(self):
        self.assertEqual(collect.infer_grade("hr 리더 채용"), "lead")
        self.assertEqual(collect.infer_grade("피플팀 리더"), "lead")
        self.assertEqual(collect.infer_grade("솔리더스인베스트먼트 인사 담당"), "member")
        self.assertEqual(collect.infer_grade("리더십 교육 담당자"), "member")

    def test_company_type_known_or_empty(self):
        groups = json.loads((ROOT / "config" / "registry.json").read_text(encoding="utf-8-sig"))["company_groups"]
        kind = lambda name: collect.apply_company_group({"company": name}, groups)["company_type"]
        for name in ("쿠팡", "에스케이그룹 (SK)", "하이브(HYBE)", "크래프톤(Krafton)"):
            self.assertEqual(kind(name), "enterprise", name)
        self.assertEqual(kind("맥킨지(McKinsey)"), "consulting")
        self.assertIsNone(kind("처음 보는 회사"))

    def test_wanted_years(self):
        self.assertEqual(collect.wanted_years({"annual_from": 3, "annual_to": 7}), {"exp_min": 3, "exp_max": 7})
        self.assertEqual(collect.wanted_years({"annual_from": 0, "annual_to": 100}), {"exp_min": 0})
        self.assertEqual(collect.wanted_years({}), {})


if __name__ == "__main__":
    unittest.main()
