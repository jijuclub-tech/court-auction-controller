# 외부 업체 부가 수집 명세 (기사·이슈·추천물건·조회순위)

- 작성: 2호(비서), 2026-12-15 21:40 KST. 근거: 한영님 2026-12-15 21:17 KST 지시(12/12 11:53 '추천물건 필요 없음'을 대체).
- 구현 요청: ChatGPT가 `SecretaryCollector`(헌법 제8조)를 상속한 모듈로 구현한다. 2호는 코드를 직접 만들지 않는다.
- 대상 PC: lg15(2호기). 이미 도는 등기부 수집 순환 안에서 **한 업체 차례마다 1회**만 실행한다. 새 브라우저·새 탭을 만들지 않고 크롬 탭 1개를 쓴다. 한영님이 PC를 쓰면 기다린다(사용자 작업 중 대기 유지).
- 아래 URL·구조는 2026-12-15 21:18~21:35 KST에 공개 페이지를 박스에서 읽거나(요청 간 6~7초), 기존 자료(`site_results_PATTERN.md`, `top100-daily/METHODS.md`, 2호 마이옥션 메모)에서 가져왔다. 로그인 필요 화면은 직접 열어 보지 않았고 "확인 못 함"으로 적었다.

## 0. 공통 규칙

| 항목 | 값 |
|---|---|
| 수집 종류 | `news`(기사), `issue`(이슈·칼럼·저널·속보), `recommend`(추천물건), `rank`(조회순위·인기물건) |
| 빈도 | 업체 차례마다 종류별 **목록 화면 1쪽 1회**. 상세·물건 일괄 내려받기 금지. 같은 업체·같은 종류는 하루 최대 2회 |
| 요청 상한 | 업체 차례당 목록 화면 8개 이하, 요청 사이 6초 이상(사람 속도), 화면 열기 실패·429·차단 시 해당 업체 30분 쉬고 다음 업체로 이동(우회 금지) |
| 항목 상한 | news 30, issue 30, recommend 30, rank 50. 목록 맨 위부터 |
| 로그인 | 크롬에 저장된 로그인만 사용. 아이디·비밀번호를 읽거나 출력하지 않음. 로그인 풀리면 저장된 로그인으로 다시 로그인 |
| robots.txt·약관 | 업체별 아래 표의 "제한" 칸을 지킨다. 제한이 걸린 주소는 **자동 요청하지 않고**, 사람이 보는 화면과 같은 크롬 탭에서 렌더된 목록만 읽는다. 한영님 판단이 필요한 곳은 "한영님 확인"으로 표시 |
| 개인정보 | 회원 정보·연락처 저장 금지. GitHub에 수집 데이터 올리지 않음(코드·명세만) |

### 저장 필드(항목 1건)

`site`, `type`(news/issue/recommend/rank), `rank`(없으면 null), `title`, `category`, `date`(게시일, 없으면 null), `url`, `case_number`(사건번호, 예 2025타경12345, 없으면 null), `court`, `address`, `view_count`(조회수, 없으면 null), `interest_count`(관심등록수, 없으면 null), `source`(출처 기관명), `observed_at`(KST), `item_hash`(SHA-256).
모르는 값은 null. 추측해서 채우지 않는다.

### 저장·전달 형식

1. PC 안: `C:\BIDGUARD\collector2_out\external_extra\YYYYMMDD\<site>_<type>.json` (하루·업체·종류당 1파일, 같은 날 두 번째 실행은 `_2`를 붙이지 않고 같은 파일에 `runs[]`로 추가). 표 보기용 CSV를 같은 이름으로 함께 만든다.
2. 전달: 관제기 `POST /api/v1/ingest/batches`(`bot_id`, `dataset=external_extra_<type>`, `batch_id`, `source_url`, `source_published_at`, `observed_at`, `source_hash`, `payload`, `evidence_refs`). 한영님 지시(12/15 21:17)로 NAS 대신 관제기 직접 경로를 우선한다. 관제기 수신이 안 될 때만 `put_pending`에 쌓고, 전송 뒤 SHA-256을 비교해 같을 때만 지역 사본을 지운다. 수신 API가 아직 없으면 JSON만 준비하고 "전송 못 함"으로 기록한다(완료로 쓰지 않음).
3. 파일마다 `SHA256SUMS.txt` 한 줄. 전송 확인 전에는 원본을 지우지 않는다.

### 중복 제거

- 키: `site + type + (case_number 있으면 case_number, 없으면 url)`.
- 같은 날 같은 키는 1건만 두고 `seen_count`를 올린다.
- 다른 날 같은 키는 새 줄로 두되 `first_seen`을 유지한다(순위·조회수 변화 추적용).
- 사건번호는 법원과 함께 정규화(`법원|연도타경번호`)한다. 통영·진주처럼 같은 번호가 다른 법원에 있을 수 있다.

## 1. 업체별 위치

범례: ✅ 공개 화면에서 확인(2026-12-15), 🔒 로그인·제한으로 열지 않음, ❓ 확인 못 함.

### 1.1 지지옥션 (ggi.co.kr) — 대전·충남 담당

| 종류 | 위치 | 상태 |
|---|---|---|
| rank | 홈 '지지옥션 발견 > 조회수TOP' (홈 '더보기' 링크) | ❓ 홈은 Next.js로 브라우저에서 불러와 박스에서 목록이 비어 있음 |
| recommend | 홈 '경매추천(무료)', '공매추천(무료)' 탭 | ❓ 같은 이유 |
| news | 홈 '경매뉴스 더보기', '단독속보' | ❓ |
| issue | 홈 '오늘의브리핑', '카툰경매', '공지사항' | ❓ |

- 제한: `robots.txt`가 `/main.asp`·`/home.asp` 외 전체 Disallow이고 홈 하단에 프로그램 무단 수집 금지 문구가 있다. **자동 요청 금지, 로그인된 크롬 탭에서 홈 화면 렌더 결과만 읽는다.** 한영님 확인 필요(유료 가입 범위와 약관).
- 사건번호가 목록에 있으면 대전·충남만 남기고 나머지는 버리지 않고 `region` 필드만 달아 저장한다.
- 2026-12-11 확인: 비로그인에서 결과검색·개찰생중계는 유료 안내로 막힘(`site_results_PATTERN.md`).

### 1.2 옥션원 (auction1.co.kr) — 서울 담당 (굿옥션 대체)

| 종류 | 위치 | 상태 |
|---|---|---|
| news | `https://www.auction1.co.kr/etc_service/news_list.php?n_code=1&page_code=601210` (부동산뉴스, 번호·제목·출처·날짜, 20건/쪽) | ✅ 20건 |
| issue | `.../etc_service/news_list.php?n_code=3&page_code=601110` (전문가칼럼) | ❓ 표본 안 받음 |
| rank | 메뉴 '조회수 랭킹' = `/auction/ca_top20.php` | 🔒 `/auction/` 전체가 robots Disallow + 유료 로그인 |
| recommend | 메뉴 '뉴스관련경매물건' = `/auction/ca_news_theme.php`, '샘플보기' `/auction/ca_sample.php`, 홈 '반값 경매물건' 등 | 🔒 같은 이유 |

- 굿옥션(goodauction.com)은 11/19~11/24 박스 확인에서 도메인 판매 화면(/lander)이었고 오늘은 다시 확인하지 않았다 ❓. 12/14 지시로 서울 담당은 옥션원이다.
- 뉴스 본문은 국토교통부 등 보도자료 전재다(출처 칼럼에 기관명).

### 1.3 두인경매 (dooinauction.com) — 전국(대전·충남·서울 제외)

| 종류 | 위치 | 상태 |
|---|---|---|
| recommend | 홈 '두인 테마 추천' 9개(`/ca/caList.php?mainLink=newToday`, `seoulApt10`, `seoulApt4`, `house2`, `half`, `over1year`, `over9`, `factory`, `special` 등) | ✅ 테마 9개(링크·이름만. 물건 목록은 🔒) |
| recommend | 홈 '오늘의 샘플물건' `/ca/caSample.php`, '전문가코멘트' `/ca/caExpert.php` | 🔒 홈에서 JS로 채워지고 `/ca/`는 robots Disallow |
| rank | 메뉴 '조회수랭킹' = `/ca/caTopView.php` | 🔒 robots Disallow, 회원 화면 |
| news | `/board/boList.php?board_id=news` (홈 '부동산 뉴스 전체보기') | ❓ 박스에서 목록이 비어 있음(브라우저 로딩 추정, 확인 못 함) |
| issue | `/board/boList.php?board_id=column`(전문가칼럼), `policy`, `loan`, `notice` | ❓ 같은 이유 |

- 12/12 지시: 두인은 먼저 로그인 없이 공개 노출만. 로그인은 한영님이 정한 뒤에 한다.

### 1.4 모두의경매 (md-gm.com) — 전국

| 종류 | 위치 | 상태 |
|---|---|---|
| news | `https://md-gm.com/news` ('그 밖의 소식', 분야·제목·요약) | ✅ 19건 (제목 날짜는 화면 상단 '12월 15일') |
| issue | `https://md-gm.com/journal` (주간 브리핑·시장 분석, 편집팀) | ✅ 10건 |
| recommend | 홈 '나를 위한 추천' | ❓ 개인화 영역이라 수집 제외 제안 |
| rank | 조회순위·인기물건 화면 | ❓ 홈·메뉴에서 찾지 못함. 앱·로그인 화면에 있는지 확인 못 함 |
| (참고) 결과 | `/results?date=YYYY-MM-DD` 비로그인 목록 | 기존 자료 확인 |

- robots: 일반 봇은 `Crawl-delay: 10`, `/news?`(질의 붙은 주소)·`/auctions?`·`/search`·`/api/`·`/map?` Disallow. **`/news`, `/journal`만 요청하고 `?date=` 같은 질의는 붙이지 않는다.** 요청 간격 10초 이상.

### 1.5 요이땅 (yoiddang.co.kr) — 전국 참고용

| 종류 | 위치 | 상태 |
|---|---|---|
| news | `https://yoiddang.co.kr/cms/index.php?r=board/news` (부동산소식) | ✅ 25건 |
| news | `.../index.php?r=board/yoiddangnews` (언론기사·블로그&카페, 작성자·날짜·조회수) | ✅ 20건(날짜 '월.일', 조회수 포함) |
| issue | `.../index.php?r=board/column` (AI 칼럼, 분류·조회수) | ✅ 20건 |
| rank | 홈 '인기 조회 물건'·'인기 검색 사건번호', `/list.php?mode=popular`('인기물건' 탭) | ❓ 화면은 JS가 불러옴. 박스에서 목록 비어 있음 |
| recommend | 홈 메뉴 '추천'은 사이트 HTML 주석에 "작업중(오픈 시 주석 해제)" | ❓ 아직 없음 |

- 요이땅 `robots.txt`: `/engine/api.php`(JSON)는 Disallow, `format=html`만 Allow. 과거(11/19~) 수집은 `api.php?action=popular_items&limit=9&days=7`, `popular_searches&limit=9` JSON을 직접 불렀다. **이번 구현은 JSON 직접 호출 대신 크롬 탭에서 렌더된 '인기물건' 화면을 읽는 방식으로 하고**, JSON 호출은 한영님이 정하기 전까지 쓰지 않는다.
- 로그 기록용 `log_view`·`log_search` API는 조회수를 부풀리므로 호출하지 않는다(기존 규칙).

### 1.6 참고: 마이옥션 (my-auction.co.kr, 로그인 필요)

2호 메모(2026-11-19)에서 가져온 위치이며 이번에 다시 열지 않았다 ❓: 조회수 TOP `/auction/top_list.php`(사건번호·법원·조회수·물건, 쪽 넘김), 추천물건 `/auction/recommend.php`, 경매일정 `/auction/calendar.php`, 홈 추천·경매마당. 한영님 12/15 지시 목록에는 없으므로 순환에 넣을지 한영님이 정한다.

## 2. 매일 순위 100 (한영님 12/15 21:17 지시)

한영님 원칙: 법원 **관심물건 등록수**를 최우선으로 한다. 조회수·관심등록수가 많아도 **노출 기간으로 나눠 보정**하고, **첫 매각기일**을 기준으로 지난 날수와 남은 날수에 따라 가중치를 둔다.

초안(계수는 한영님 확인 전):

- `d0` = 오늘 − 첫 매각기일(일). 양수는 지난 날수, 음수는 남은 날수.
- 노출 기간 `E` = max(1, 공고일~오늘 일수). 공고일을 모르면 첫 매각기일−28일을 쓰고 `E_estimated=true`로 표시.
- 보정 관심도 `I = 법원_관심등록수 / E`, 보정 조회도 `V = max(업체별 조회수) / E`(업체 조회수는 업체마다 단위가 달라 업체 안에서 백분위로 바꾼 뒤 합친다).
- 기일 가중치 `w(d0)`: 매각 전 남은 날이 적을수록(예: −7~0일) 크게, 이미 지난 물건·매각 완료·취하는 0. 곡선과 계수는 **한영님 확인 필요**.
- 순위 점수 = `w(d0) × (0.7 × 백분위(I) + 0.3 × 백분위(V))` (0.7/0.3은 임시값). 업체 추천물건에 오른 횟수는 동점 정렬에만 쓴다.
- 법원 관심등록수를 못 받은 물건은 `interest_count=null`로 두고 조회도만으로 순위를 매기지 않고 "관심수 미확인" 표시를 붙인다.
- 입력은 위 `rank`·`recommend` 저장 결과 + 법원 수집 결과(관심물건등록수). 산출물은 `top100_YYYYMMDD.json`(순위, 사건번호, I, V, d0, E, 근거 사이트) 이며 같은 경로로 관제기에 올린다.

## 3. 구현 요청 체크리스트(ChatGPT)

1. `SecretaryCollector` 상속, 시험에 상속 검사 포함(헌법 제8조).
2. 업체 차례 안 1회, 상한·간격·차단 대기(헌법 제9조 눈치)를 지킨다.
3. 크롬 탭 1개, 한영님 작업 중 대기, 저장된 로그인 사용(비밀번호 읽기 금지).
4. 위 필드로 JSON/CSV 저장, SHA-256, 관제기 ingest 전송, 중복 제거.
5. 회귀 시험: 기존 등기부 순환·속도·차단 대기가 그대로 동작할 것. 이 모듈이 실패해도 기존 순환은 계속 돈다.
6. 사이트 구조가 바뀌어 목록이 비면 저장하지 않고 `empty_list` 로그와 화면 캡처를 남긴다.

## 4. 표본(2026-12-15, 박스에서 공개 페이지 1회씩)

박스 `/workspace/external_extra/20261215/`: `yoiddang_news.json`(25), `yoiddang_press.json`(20), `yoiddang_column.json`(20), `modoo_news.json`(19), `modoo_journal.json`(10), `auction1_news.json`(20), `dooin_recommend_theme.json`(9). 지지옥션·두인 목록·조회순위·요이땅 인기물건은 표본 없음(위 사유).
