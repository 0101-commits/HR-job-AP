# HR 채용 레이더

기업 채용 사이트를 원천으로 삼는 HR 직무 채용공고 애그리게이터입니다. 이 저장소는 GitHub Pages 정적 앱, 데이터 스키마, 분류 엔진, 커버리지 가드, Actions cron 골격을 포함합니다.

## 구성

- `index.html` - GitHub Pages 진입점
- `assets/styles.css` - 날짜별 장부 모양의 화면. 저장한 공고 제목에 형광펜이 그어진다. 밝은 화면만 있다
- `assets/app.js` - 공고 목록, 훑어보기(한 건씩 넘기기), 저장, 조건, 단축키(j, k, b, Enter). 보는 상태는 주소의 `#` 뒤에 남는다
- `data/jobs.json` - 공고 데이터
- `data/coverage.json` - 소스별 커버리지 상태
- `data/meta.json` - 갱신 메타데이터
- `config/registry.json` - 수집 대상과 collector 매핑
- `scripts/collect.py` - 분류, 중복 병합, 커버리지 가드, 데이터 검증
- `.github/workflows/collect.yml` - KST 09, 13, 17시 갱신 및 Pages 배포
- `tests/test_classifier.py` - 분류 엔진 단위 테스트

## 로컬 실행

아래 명령은 Windows 기준입니다. 맥에는 `python` 명령이 없으므로 터미널에서 `python` 대신 `python3`을 씁니다.

```powershell
python -m http.server 8000
```

브라우저에서 `http://localhost:8000`을 엽니다. `file://`로 열면 브라우저 보안 정책 때문에 JSON 로딩이 막힐 수 있습니다.

## 데이터 검증

```powershell
python scripts/collect.py --check
python -m unittest discover -s tests
```

## 운영 메모

- 사람인 API 키는 `SARAMIN_API_KEY` secret으로 등록하면 L3 안전망 collector를 연결할 수 있습니다.
- 산업군/협회 채용게시판: 금융투자협회(KOFIA), 한국벤처캐피탈협회(KVCA), 한국표준협회(KSA), 한국보건산업진흥원(KHIDI) 수집기가 활성화되어 있습니다. KVCA는 VC업계 회원사 공고, KSA는 표준·품질·교육 산업 공고, KHIDI는 보건산업 채용공고(접수기간 마감일 기준)를 가져옵니다.
- 실제 사이트별 직수집은 `config/registry.json`의 source를 활성화하고 `scripts/collect.py`의 collector 함수를 채우는 방식으로 확장합니다.

## 공개 범위(Visibility) 주의

- 배포 URL: <https://0101-commits.github.io/HR-job-AP/> (GitHub Pages, Actions 배포)
- 2026-09-28 private 전환 결정. private 저장소에서는 GitHub Free 플랜이면 Pages가 중단되고 `deploy` job이 실패합니다. Pro 이상 플랜에서는 Pages는 유지되지만 사이트 자체는 계속 공개 상태입니다.
- private 저장소의 Actions는 월 무료 사용량(분) 한도가 적용됩니다. 현재 cron은 하루 3회입니다.
