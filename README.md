# store-kaching

Daily sales digest for App Store, Microsoft Store and Google Play, sent to Telegram.

GitHub Actions가 매일 00:00 UTC에 각 스토어를 조회해, **새로 집계된 날짜**의 판매를
텔레그램 한 메시지로 보낸다. 이미 보낸 날짜는 다시 보내지 않는다.

```
App Store    11/29  $25.45
MS Store     11/29   $2.12
Google Play  11/29   $4.20
합계                $31.77
7일                $142.30

[App Store]
Lifetime EarlyBird  3건  $20.37
Pro Monthly         2건   $5.08

[MS Store]
Pro (Monthly)  1건  $2.12

[Google Play]
Premium · monthly  2건  $4.20
```
(숫자는 예시)

금액은 전부 **실수령액**(세금·스토어 수수료를 뺀 금액), USD. 위쪽은 스토어별 새 날짜 한 줄씩과 합계,
"7일"은 스토어마다 반영된 마지막 날까지 7일의 합. 아래쪽은 스토어별로 새 날짜들의 상품별 건수·금액(큰 순).
상품명은 스토어에 앱이 하나뿐이면 상품명만, 여럿이면 앱 이름을 앞에 붙인다. 열을 맞추려고 고정폭(`<pre>`)으로 보낸다.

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
  환불 행은 원래 주문의 결제일로 들어오므로 이미 보낸 날짜라면 "최근 7일" 줄에만 반영된다. 부분 환불은 금액만 뺀다.
  상품은 `Product Title`의 `상품명 (앱 이름)`에서 나누고, 구독은 같은 제목의 월간·연간이 섞이지 않게 기본 요금제 ID를 붙인다.
- "최근 7일"은 스토어별로 데이터가 반영된 마지막 날까지의 7일이다. 이미 보낸 날짜에 나중에 생긴 정정은 날짜별 줄로 다시 보내지 않지만 이 줄에는 반영된다.

## 실패 처리

- 한 스토어가 실패해도 나머지는 보낸다. 실패한 스토어는 `스토어 조회 실패` 한 줄로 나오고,
  이틀 이상 이어지면 `(n일째)`가 붙는다 (인증 만료처럼 계속되는 실패를 알아채도록). 사유는 Actions 로그에 남는다.
- 실패가 하나라도 있으면 메시지를 보낸 뒤 워크플로 실행이 실패(exit 1)로 끝나, GitHub 실패 알림도 간다.
- 텔레그램 발송이 실패하면 상태를 저장하지 않아 다음 실행에서 같은 날짜를 다시 보낸다.
- 새 날짜도 실패도 없으면 아무것도 보내지 않는다.

## 상태 (이미 보낸 날짜)

`actions/cache`에 JSON 하나(`.state/state.json`)로 둔다. 스토어별로 보낸 날짜와 연속 실패 정보만 있고 금액·건수는 없다.

- 저장소 파일 커밋: 공개 저장소에 매일 커밋이 쌓이고, 매출 수치는 커밋할 수 없다.
- 아티팩트: 공개 저장소의 아티팩트는 누구나 내려받을 수 있다.
- 캐시: 내려받기 링크가 없고 워크플로 안에서만 읽힌다. 다만 포크 PR의 워크플로도 기본 브랜치 캐시를 읽을 수 있어서
  날짜만 둔다. 매일 실행되므로 7일 미사용 만료에 걸리지 않는다.
  캐시를 잃으면(첫 실행 포함) 스토어별 판매가 있는 최신 하루만 보내고 나머지는 보낸 것으로 친다 — 한 달치를 다시 쏟아내지 않는다.

## 다시 보내기

Actions에서 `daily sales` 워크플로를 수동 실행(Run workflow)할 때 `resend`를 켜면, 이미 보낸 날짜라도
스토어별 판매가 있는 최신 하루를 다시 보낸다. 상태에는 같은 날짜가 그대로 "보냄"으로 남으므로 다음 예약 실행에 영향이 없다.
로컬에서는 `--resend`.

공개 저장소의 Actions 로그는 누구나 볼 수 있으므로, 실제 실행에서는 메시지 본문(금액)을 로그에 찍지 않고
날짜와 실패 사유만 찍는다. `--dry-run`일 때만 본문을 출력한다.

공개 저장소의 예약 워크플로는 60일 동안 저장소 활동이 없으면 GitHub이 꺼 버리므로, 매 예약 실행 끝에 워크플로를
다시 활성화하는 API를 호출해 그 시계를 되돌린다.

## Secrets

| 이름 | 값 |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | 텔레그램 봇 토큰 |
| `TELEGRAM_CHAT_ID` | 보낼 채팅 ID |
| `ASC_KEY_ID` | App Store Connect API 키 ID |
| `ASC_ISSUER_ID` | App Store Connect issuer ID |
| `ASC_VENDOR_NUMBER` | Sales and Trends 공급업체 번호 |
| `ASC_PRIVATE_KEY` | `AuthKey_<키 ID>.p8` 파일 내용 전체 (PEM). 키 역할에 Sales 권한 필요 |
| `MS_TENANT_ID` | Entra 테넌트 ID |
| `MS_CLIENT_ID` | Partner Center에 연결된 앱 등록의 클라이언트 ID |
| `MS_CLIENT_SECRET` | 그 앱 등록의 클라이언트 시크릿 값 |
| `GOOGLE_PLAY_SA_KEY` | 서비스 계정 JSON 키 파일 내용 전체. Play Console에서 그 계정에 재무 데이터 보기 권한 필요 |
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
