# store-kaching

Daily sales digest for App Store, Microsoft Store and Google Play, and new App Store and
Microsoft Store reviews, sent to Telegram.

GitHub Actions가 매일 00:00 UTC에 각 스토어를 조회해, **새로 집계된 날짜**의 판매를
텔레그램 한 메시지로 보낸다. 이미 보낸 날짜는 다시 보내지 않고, 보낸 뒤 숫자가 바뀌었으면 **수정** 한 줄로 알린다.

<pre>
합계 $31.77
7일 $142.30

MS Store 11/27 수정: $10.20 → $12.32 (AirPair 평생권 +1)

<b>App Store</b>
11/29 $25.45
• Lifetime EarlyBird 3건 $20.37
• Pro Monthly 2건 $5.08

<b>MS Store</b>
11/29 $2.12
• Pro (Monthly) 1건 $2.12

<b>Google Play</b>
11/29 $4.20
• Premium · monthly 2건 $4.20
</pre>
(숫자는 예시)

금액은 전부 **실수령액**(세금·스토어 수수료를 뺀 금액), USD. 맨 위는 새 날짜들의 합계와 "7일"(스토어마다 반영된
마지막 날까지 7일의 합), 그다음은 수정과 조회 실패(있을 때만). 이어서 스토어별로 새 날짜마다 한 줄씩 금액과,
그 날짜들의 상품별 건수·금액(큰 순).
상품명은 스토어에 앱이 하나뿐이면 상품명만, 여럿이면 앱 이름을 앞에 붙인다.
휴대폰에서 읽기 쉽게 고정폭 표가 아닌 일반 메시지로 보내고(텔레그램 HTML, 스토어 이름만 굵게), 텔레그램 글자 수 제한을
넘으면 넘치는 줄부터 빼고 `…`로 끝낸다.

## 스토어

| 스토어 | 데이터 | 금액 | 지연 |
| --- | --- | --- | --- |
| App Store | App Store Connect `salesReports` (DAILY / SALES / SUMMARY 1_1) | `Developer Proceeds` × `Units` (이미 세금·수수료 뺀 금액). 통화가 섞여서 USD로 환산 | 약 1일. 아직 없는 날은 404 |
| Microsoft Store | Store analytics `inappacquisitions` (계정의 모든 앱) | (`purchasePriceUSDAmount` − `purchaseTaxUSDAmount`) × (1 − 15%). 15%는 비게임 Windows 앱 수수료 (App Developer Agreement; 게임 12%, Xbox 30%) | 약 2일. 2일 이상 지난 날만 센다 |
| Google Play | Cloud Storage의 예상 판매 실적 보고서 `sales/salesreport_YYYYMM.zip` (이번 달 + 전월) | (`Charged Amount` − `Taxes Collected`) × (1 − 수수료). 수수료는 구독 15%, 일회성은 `First USD 1M Eligible`=Yes면 15%, 아니면 30% (수익 보고서 `earnings/`의 Google fee 행으로 확인). 통화가 섞여서 USD로 환산 | 수 일. 파일이 기록된 날보다 2일 이상 앞선 날만 센다 |

- App Store·Google Play 환산 환율은 [ExchangeRate-API](https://www.exchangerate-api.com)의 무료 엔드포인트
  (`open.er-api.com`, 하루 1회 갱신)를 쓴다. 환율을 못 받은 통화는 `+ EUR 1.00`처럼 따로 붙는다.
- 환불은 건수·금액 모두 음수로 합산된다 (건수는 순건수).
- Google Play 수수료율은 추정이 아니라 수익 보고서(2026-08~10)의 `Google fee` ÷ `Charge` 비율로 확인한 값이다
  (`Charge` = 판매 보고서의 `Item Price` = 결제액 − 세금). 구글 정책이 바뀌면(`Fee Description`의 새 값 등)
  `kaching/googleplay.py`의 `fee_rate`를 같은 방식으로 다시 확인할 것. 브라질·대만 등의 월별 원천징수 행은 반영하지 않는다.
- Google Play: 월별 파일은 하루 한 번쯤 통째로 다시 쓰이고 최근 주문이 며칠 늦게 붙기도 해서, 파일이 마지막으로 기록된 날의
  2일 전까지만 반영된 것으로 본다. 월말 며칠은 다음 달에 전월 파일로 들어오므로 전월 파일도 함께 읽는다.
  환불 행은 원래 주문의 결제일로 들어오므로 이미 보낸 날짜라면 그날이 최근 7일 안일 때 수정 알림으로 나가고, 그보다 오래된 날이면 따로 알리지 않는다. 부분 환불은 금액만 뺀다.
  상품은 `Product Title`의 `상품명 (앱 이름)`에서 나누고, 구독은 같은 제목의 월간·연간이 섞이지 않게 기본 요금제 ID를 붙인다.
- "최근 7일"은 스토어별로 데이터가 반영된 마지막 날까지의 7일이다.

## 수정 알림 (이미 보낸 날짜가 바뀌면)

스토어는 최근 며칠의 숫자를 여러 번 고친다(MS Store의 `inappacquisitions`는 2~3일 동안 건이 사라졌다 다시 나타나거나
국가가 바뀌기도 한다. Google Play의 환불도 원래 결제일로 들어온다). 그래서 매 실행마다 스토어별로 데이터가 반영된
마지막 날까지 **7일** 안의 이미 보낸 날짜를 다시 집계해, 보낸 때와 달라졌으면 그날 메시지에 한 줄을 넣는다.

```
MS Store 12/3 수정: $10.00 → $12.10 (AirPair 평생권 +1)
App Store 12/2 수정: $8.40 → $0.00 (AudioCast Lifetime -1)
```

- 비교 단위는 날짜별 (앱, 상품, 통화)의 건수와 금액(센트 단위). 괄호 안은 바뀐 상품과 건수 차이, 건수는 같고 금액만
  바뀌었으면 `금액 변동`. 앞뒤 합계는 둘 다 오늘 환율로 USD 환산한 값이다.
- 금액은 **원 통화**로 비교하므로 환율이 바뀐 것만으로는 수정 알림이 나가지 않는다.
- 같은 변경은 한 번만 알린다. 알린 뒤 저장해 둔 값을 새 값으로 바꾼다. 다시 바뀌면 그때 또 알린다.
- 수정 알림도 그날 보낸 메시지로 친다. 수정만 있는 날도 `새 집계 없음`은 보내지 않는다.
- 스토어 데이터가 온전히 덮지 않는 날(App Store 리포트가 빠진 날 이전, Google Play 전월 파일이 없을 때 전월)은
  비교하지 않는다 — 모르는 것을 0건으로 보지 않도록.
- 저장해 둔 값이 없는 날(이 기능 배포 직후, 캐시를 잃었을 때, 봇 토큰을 바꿨을 때)은 알리지 않고 그때 값을 기준으로 삼는다.
- `resend`로 다시 보내는 날은 날짜별 줄로 통째로 나가므로 수정 줄을 따로 붙이지 않는다.

## 실패 처리

- 한 스토어가 실패해도 나머지는 보낸다. 실패한 스토어는 `스토어 조회 실패` 한 줄로 나오고,
  이틀 이상 이어지면 `(n일째)`가 붙는다 (인증 만료처럼 계속되는 실패를 알아채도록). 사유는 Actions 로그에 남는다.
- 실패가 하나라도 있으면 메시지를 보낸 뒤 워크플로 실행이 실패(exit 1)로 끝나, GitHub 실패 알림도 간다.
- 텔레그램 발송이 실패하면 상태를 저장하지 않아 다음 실행에서 같은 날짜를 다시 보낸다.
- 새 날짜도 수정도 실패도 없으면 `새 집계 없음 (App Store 12/2 · MS Store 12/2 · Google Play 12/1까지 반영)` 한 줄을 보내
  실행됐다는 것과 스토어별 반영 날짜를 알린다. UTC 날짜 기준 하루 한 번만 보내고, 그날 이미 메시지(새 매출·실패)가
  나갔으면 보내지 않는다.
- 예비 실행(`schedule`)이 그날 먼저 알린 조회 실패는 뒤이은 실행이 다시 알리지 않는다. 다른 새 소식이 있어 메시지가 나갈 때는 함께 적는다.

## 상태 (이미 보낸 날짜)

`actions/cache`에 JSON 하나(`.state/state.json`)로 둔다. 저장소에는 커밋하지 않는다(`.gitignore`의 `.state/`).
스토어별로 보낸 날짜와 연속 실패 정보, 마지막으로 메시지를 보낸 날(`last_sent`, UTC), 예비 실행이 조회 실패를 알린 날(`backup_told`, UTC)은 평문이다.
수정 알림에 필요한 최근 7일의 날짜별 요약(앱·상품·통화별 건수와 금액)은 **암호화해서만** 둔다(`sums`):
`TELEGRAM_BOT_TOKEN`에서 HKDF로 만든 키로 AES-GCM. 포크 PR의 워크플로는 캐시는 읽어도 secret은 못 받으므로 열 수 없다.
봇 토큰을 바꾸면 예전 요약을 못 열 뿐이고, 그 실행에서 조용히 새 기준값을 채운다.

- 저장소 파일 커밋: 공개 저장소에 매일 커밋이 쌓이고, 매출 수치는 커밋할 수 없다.
- 아티팩트: 공개 저장소의 아티팩트는 누구나 내려받을 수 있다.
- 캐시: 내려받기 링크가 없고 워크플로 안에서만 읽힌다. 다만 포크 PR의 워크플로도 기본 브랜치 캐시를 읽을 수 있어서
  날짜만 평문으로 두고 매출 요약은 위처럼 암호화한다. 매일 실행되므로 7일 미사용 만료에 걸리지 않는다.
  캐시를 잃으면(첫 실행 포함) 스토어별 판매가 있는 최신 하루만 보내고 나머지는 보낸 것으로 친다 — 한 달치를 다시 쏟아내지 않는다.

## 다시 보내기

Actions에서 `daily sales` 워크플로를 수동 실행(Run workflow)할 때 `resend`를 켜면, 이미 보낸 날짜라도
스토어별 판매가 있는 최신 하루를 다시 보낸다. 상태에는 같은 날짜가 그대로 "보냄"으로 남으므로 다음 예약 실행에 영향이 없다.
로컬에서는 `--resend`.

공개 저장소의 Actions 로그는 누구나 볼 수 있으므로, 실제 실행에서는 메시지 본문(금액)을 로그에 찍지 않고
날짜와 실패 사유만 찍는다. `--dry-run`일 때만 본문을 출력한다. 어디서 시간이 걸렸는지 보이도록 스토어마다 조회가
끝나는 즉시 소요 시간과 함께 한 줄씩 찍고, 텔레그램 발송 시간과 HTTP 재시도(호스트·상태 코드·대기 시간만)도 남긴다:

```
App Store: 새 날짜 2026-12-03 (반영 2026-12-03) · 4.1초
재시도 2/5: manage.devcenter.microsoft.com HTTP 503, 5초 대기
MS Store: 새 날짜 2026-12-03 (반영 2026-12-03) · 12.3초
Google Play: 새 날짜 없음 (반영 2026-12-02) · 2.7초
텔레그램 발송 완료 · 0.6초
```

공개 저장소의 예약 워크플로는 60일 동안 저장소 활동이 없으면 GitHub이 꺼 버리므로, 매 예약 실행 끝에 워크플로를
다시 활성화하는 API를 호출해 그 시계를 되돌린다.

## 실행 방식

GitHub의 `schedule` 이벤트가 이 저장소에서는 제때 발화하지 않아(매일 실행은 12~19시간씩 늦는다), 외부 cron(cron-job.org)이 `reviews`(10분마다)와
`daily sales`(매일 09:00 KST)를 `workflow_dispatch` API로 깨운다.

```
POST https://api.github.com/repos/ssk-play/store-kaching/actions/workflows/<file>/dispatches
{"ref":"main"}
```

`<file>`은 `reviews.yml` 또는 `daily-sales.yml`. 인증은 이 저장소 한정 fine-grained 토큰(Actions 읽기·쓰기)이며,
만료일 2027-12-05 전에 새 토큰으로 갱신해 cron-job.org 설정에 넣어야 한다. 워크플로의 `schedule:`은 예비로 남겨 두었다.
같은 시각에 둘 다 실행돼도 상태 파일과 concurrency 그룹 덕분에 같은 내용을 두 번 보내지 않는다.

`daily sales`의 예비 실행(`--backup`)은 같은 UTC 날짜에 메시지가 이미 나갔으면(`last_sent`) 스토어를 조회하지 않고
정상 종료한다. 상태도 그대로 두므로 그 사이 들어온 새 집계와 수정은 다음 날 리포트에 나온다. 로그에는
`예비 실행 건너뜀 — …` 한 줄이 남는다. 그날 메시지가 나가지 않았으면(실행이 없었거나 발송 실패) 예비 실행이 대신 보낸다.

## 리뷰 알림

`reviews` 워크플로가 10분마다 App Store와 Microsoft Store의 리뷰를 조회해, 아직 보내지 않은 리뷰를
텔레그램으로 보낸다. 한 번에 여러 개면 4096자 안에서 묶어 보낸다.

```
[App Store] AudioCast ★4 (USA)
Title
Body
—
제목 번역
본문 번역

[MS Store] AudioCast ★5 (KR) 1.7.4
```

| 스토어 | 데이터 | 비고 |
| --- | --- | --- |
| App Store | `GET /v1/apps` → 앱마다 `customerReviews?sort=-createdDate` 첫 페이지(최신 200개) | 글이 있는 리뷰만 나온다. 앱 버전은 API에 없어 생략. 국가는 3글자 코드. 키 역할에 Customer Support(또는 App Manager·Admin) 필요 |
| Microsoft Store | Store analytics `reviews` (계정의 모든 앱, 최근 60일) | 별점만 남긴 리뷰도 나온다(제목·본문 없이 머리줄만). 1~3일 늦게 잡힌다 |

Google Play 리뷰는 Play Console 메일로 이미 오므로 넣지 않았다.

- 앱 목록은 매번 API로 조회한다. 앱을 새로 내면 따로 설정할 것이 없다.
- 첫 실행(상태 없음)에는 API가 돌려주는 리뷰를 전부 보낸다. 그 뒤로는 새 리뷰만.
- **수정된 리뷰**: 스토어는 수정돼도 같은 리뷰 ID를 쓴다. 보낸 리뷰마다 별점·제목·본문의 지문을 저장해 두고,
  같은 ID의 내용이 바뀌면 머리줄 끝에 `(수정)`을 붙여 한 번 더 보낸다. 내용이 같으면(답글이 달리거나
  도움돼요 수가 바뀌는 등) 다시 보내지 않는다.
- **번역**: 제목·본문 아래에 한국어 번역을 붙인다. Google Cloud Translation API(v2 Basic)를 Google Play와 같은
  서비스 계정(`GOOGLE_PLAY_SA_KEY`)으로 호출한다. 그 계정의 GCP 프로젝트에서 **Cloud Translation API를 사용 설정하고
  결제 계정을 연결**해 둬야 한다(안 돼 있으면 403으로 번역 없이 원문만 간다).
  - 요금: 월 50만 자까지 무료(Basic·Advanced 합산 $10 크레딧), 넘으면 100만 자당 $20. 보낸 글자 수(공백 포함)로 과금된다.
  - 과금 줄이기: 글자 대부분이 한글이거나 글자가 없는 리뷰는 보내지 않는다(로컬 판정). 빈 제목·본문은 빼고,
    제목과 본문은 요청 하나(`q` 배열, `format=text`)로 보낸다. API가 원문을 한국어로 판정하면 번역을 붙이지 않는다.
  - 실행당 상한: 한 실행에서 보내는 글자는 기본 20,000자까지. 넘게 될 리뷰부터 그 실행의 나머지는 원문만 보낸다.
    저장소 변수(Settings → Variables) `TRANSLATE_CHAR_LIMIT`로 바꾼다(`0`이면 번역 안 함).
  - 실패: 요청마다 10초 제한, 재시도 없음. 실패한 리뷰는 원문만 보낸다. 인증 실패·401·403이면 그 실행의 남은 리뷰는
    바로 번역을 건너뛰고, 그 밖의 실패(429 등)는 2번째에서 건너뛴다. 번역 실패로 텔레그램 알림을 보내거나 실행을
    실패 처리하지 않는다(번역이 빠진 메시지가 곧 신호다). 로그에는 사유(`HTTP 403 PERMISSION_DENIED ...`)와
    `번역 N건, M자 보냄` 같은 숫자만 남긴다.
  - 번역은 지문에 들어가지 않아 이미 보낸 리뷰를 번역 붙여 다시 보내지 않는다. 번역문은 저장하지 않으므로 수정된 리뷰와
    `resend`는 다시 번역한다(그만큼 과금되지만 실행당 상한 안이다).
  - 예전에는 키 없는 웹 엔드포인트(`translate_a/single?client=gtx`)를 썼으나 GitHub Actions IP에서 HTTP 429로 막혀 바꿨다.
- **실패**: 한 스토어가 실패해도 다른 스토어는 보낸다. 일시적 오류로 울리지 않게 2회 연속 실패부터
  `[MS Store] 리뷰 조회 실패: 사유 (2026-12-01 09:10 UTC부터)`를 보내고, 이어지는 동안은 하루(UTC) 1회만 보낸다.
  10분마다 도는 워크플로라 스토어 실패로는 실행을 실패 처리하지 않는다(매번 GitHub 실패 메일이 가므로).
  텔레그램 발송이 실패할 때만 실행이 실패하고, 보내지 못한 리뷰는 다음 실행에서 보낸다.
- **상태**: `actions/cache`의 `.state/reviews.json`. 스토어별로 보낸 리뷰 ID·지문·날짜와 실패 정보만 있다
  (리뷰는 공개 정보). 내용이 바뀐 실행에서만 새로 저장한다. 400일 넘게 지나 스토어가 더 이상 돌려주지 않는 ID는 지운다.
  캐시를 잃으면 첫 실행처럼 API가 돌려주는 리뷰를 다시 다 보낸다 — 10분마다 쓰여서 7일 미사용 만료에는 걸리지 않는다.
- 겹쳐 실행되지 않게 `concurrency`로 묶고, 예약 실행은 하루 한 번 워크플로를 다시 활성화해 60일 비활성 정지를 막는다.
- 텔레그램은 `TELEGRAM_REVIEWS_CHAT_ID`가 있으면 그 채팅으로, 없으면 매출 digest와 같은 `TELEGRAM_CHAT_ID`로 보낸다.

- **다시 보내기**: Actions에서 `reviews`를 수동 실행(`workflow_dispatch`)할 때 `resend`를 켜면, 상태와 무관하게
  API가 지금 돌려주는 리뷰를 전부(번역 포함) 다시 보낸다. 상태는 읽기만 하고 쓰지 않으므로 다음 예약 실행은
  평소대로 새 리뷰만 보낸다. 이 실행에서는 스토어 실패를 세거나 알리지 않는다(로그에만 남는다).

로컬: `.venv/bin/python -m kaching.reviews --dry-run [--state FILE]` (ASC·MS·`GOOGLE_PLAY_SA_KEY` 환경변수는 아래와 같다. `ASC_VENDOR_NUMBER`·`PLAY_REPORTS_BUCKET`은 필요 없다). dry-run도 번역은 실제로 호출한다.

## Secrets

| 이름 | 값 |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | 텔레그램 봇 토큰 |
| `TELEGRAM_CHAT_ID` | 보낼 채팅 ID |
| `TELEGRAM_REVIEWS_CHAT_ID` | (선택) 리뷰 알림만 다른 채팅으로 보낼 때 그 채팅 ID |
| `ASC_KEY_ID` | App Store Connect API 키 ID |
| `ASC_ISSUER_ID` | App Store Connect issuer ID |
| `ASC_VENDOR_NUMBER` | Sales and Trends 공급업체 번호 |
| `ASC_PRIVATE_KEY` | `AuthKey_<키 ID>.p8` 파일 내용 전체 (PEM). 키 역할에 Sales 권한 필요, 리뷰 알림은 Customer Support 권한도 |
| `MS_TENANT_ID` | Entra 테넌트 ID |
| `MS_CLIENT_ID` | Partner Center에 연결된 앱 등록의 클라이언트 ID |
| `MS_CLIENT_SECRET` | 그 앱 등록의 클라이언트 시크릿 값 |
| `GOOGLE_PLAY_SA_KEY` | 서비스 계정 JSON 키 파일 내용 전체. Play Console에서 그 계정에 재무 데이터 보기 권한 필요. 리뷰 번역에도 쓴다(그 프로젝트에 Cloud Translation API 사용 설정·결제 연결 필요) |
| `PLAY_REPORTS_BUCKET` | 보고서 버킷 이름 (`pubsite_prod_...`, Play Console 다운로드 보고서 화면의 Cloud Storage URI) |

## 로컬 실행

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
export ASC_KEY_ID=... ASC_ISSUER_ID=... ASC_VENDOR_NUMBER=...
export ASC_PRIVATE_KEY="$(cat ~/.appstoreconnect/private_keys/AuthKey_$ASC_KEY_ID.p8)"
export MS_TENANT_ID=... MS_CLIENT_ID=... MS_CLIENT_SECRET=...
export GOOGLE_PLAY_SA_KEY="$(cat path/to/service-account.json)" PLAY_REPORTS_BUCKET=...

.venv/bin/python -m kaching --dry-run                 # 조회해서 메시지만 출력 (발송·상태 저장 없음)
.venv/bin/python -m kaching --dry-run --state FILE    # FILE 기준으로 무엇이 새로운지 보기
.venv/bin/python -m unittest discover -s tests        # 테스트
```

## 스토어 추가

`kaching/<store>.py`에 `fetch(env, today) -> Fetched`와 `STORE = Store(...)`를 만들고
`kaching/__main__.py`의 `STORES`에 넣는다. 필요한 secret은 `Store.env`에 적고 워크플로의 `env:`에 추가한다.
`fetch`는 실패 시 짧은 사유를 담은 `StoreError`를 던진다 (사유는 공개 로그에도 나가므로 비밀값·URL 금지).
