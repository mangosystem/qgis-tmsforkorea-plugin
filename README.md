TMS for Korea
=======================

한국 사용자를 위한 QGIS용 지도 타일 플러그인 (브이월드 · 네이버 · OpenStreetMap · Azure 지도, 그리고 미리보기 창의 카카오 지도).

> **v4.1.7 — QGIS 3.40 이상 · 4.x 지원**
> `master` 브랜치가 4.x 라인입니다. 레거시 WebKit 렌더러는 표준 XYZ 타일
> 프로바이더로 교체되었고, 하나의 코드로 QGIS 3.40 LTR 이상(Qt5)과
> QGIS 4.x(Qt6, 주 지원: 4.4 LTR)에서 동작합니다.
>
> 설치: QGIS 플러그인 관리자(공식 저장소)에서 **플러그인 → 플러그인 관리 및
> 설치 → 모두** 에서 "TMS for Korea" 를 검색해 설치합니다.
>
> - **v4.1.7**: 공식 저장소 보안 검사 대응(카카오 지도 창 종료 처리의 예외 정리).
>   기능은 v4.1.6 과 같습니다.
> - **v4.1.6**: QGIS 3.40 이상 지원(`qgisMinimumVersion=3.40`,
>   `qgisMaximumVersion=4.99`). 메뉴·정보 창·서브메뉴 아이콘 경로와 옛 레이어
>   변환 오류(`setVisible`) 수정. 3.0.5 에서 올리는 경우 옛 QtWebKit 방식
>   레이어(NGII 등)는 빠졌고, 카카오 지도는 공식 SDK 로 「미리보기」 창에서만
>   표시합니다(아래). 3.0.5 의 「미리보기」 창은 QtWebKit
>   없이 새로 만들어 다시 제공합니다(`웹 > TMS for Korea > 미리보기`, 기본 닫힘).
>   3.0.5 로 저장한 프로젝트를 열 수 있도록 플러그인 레이어 등록 버그를 고쳤고
>   (네이버 레이어는 XYZ 로 자동 변환, 카카오 레이어는 약관상 레이어로 열 수 없다는
>   알림과 미리보기 안내), 서비스가 끝난
>   브이월드 회색지도는 「백지도」로 교체했습니다. Azure·카카오 키는 상태
>   (미설정 / 정상 / 키 확인 필요)를 관리하고 저장 즉시 연결 시험을 합니다.
> - **v4.1.1**: 네이버 타일 미표시 버그 수정 — 네이버 CDN이 QGIS 기본
>   `User-Agent` 문자열을 차단하던 문제를 우회.
> - **v4.1.2**: 핫픽스 — Azure 키 설정 다이얼로그에서 `QLineEdit.Normal`
>   AttributeError가 발생하던 문제를 `QLineEdit.EchoMode.Normal`로 수정.
> - **v4.1.3**: 메뉴 UX 개선 — Azure 키 설정 항목을 Azure 지도 서브메뉴로
>   이동, 키 미설정 시 Azure 레이어 비활성화. 카카오 지도는 정책 차단
>   상태를 UI에 표시하는 placeholder 메뉴로 노출.
> - **v4.1.4**: UI 한글화 — 메뉴 라벨, 다이얼로그, 메시지 바, README를
>   한글 중심으로 번역. 내부 식별자는 영문 유지(프로젝트 호환성).


제공 레이어
------------------------------
| 그룹 | 레이어 | 비고 |
|---|---|---|
| 브이월드 (VWorld) | 일반지도, 백지도, 위성지도, 위성+레이블 | EPSG:3857, 인증키 불필요 |
| 네이버 지도 v5 | 일반지도, 위성+레이블, 위성지도, 지형도, 지적도 | EPSG:3857, 인증키 불필요 |
| OpenStreetMap | OSM 기본지도 | EPSG:3857, 글로벌 |
| Azure 지도 | 일반지도, 위성지도, 위성+레이블 | **구독 키 필요** (아래 안내) |
| 카카오 지도 | 일반지도, 스카이뷰(위성), 하이브리드, 지형도, 지적편집도 | **미리보기 창에서만 표시 · 본인 JavaScript 키 필요** (아래 안내) |


Azure 지도 사용법
------------------------------
1. https://azure.microsoft.com/products/azure-maps 에서 무료 S0 등급으로 가입 (개인 사용에 충분).
2. Azure 포털 → "Azure Maps" 리소스 생성 → "Authentication" 메뉴에서 **Primary Key** 복사.
3. QGIS 메뉴 `웹 → TMS for Korea → Azure 지도 → Azure 구독 키 설정…` 클릭, 키 입력.
4. 키가 저장되면 Azure 레이어 3종이 활성화됩니다. 미설정 상태에서는 회색으로 표시됩니다.
5. 키 변경/삭제 시 QGIS 재시작 불필요. 키 설정 대화상자의 **「키 지우기」** 버튼(키가 저장돼
   있을 때만 활성, 확인 창 후 삭제) 또는 값을 비우고 확인하면 키가 삭제됩니다.
6. 키를 저장하면 바로 연결 시험(타일 1장)을 하고 결과를 알려 줍니다(실패해도 키는 저장됩니다).
   Azure 가 키를 거부(401/403)하면 레이어 항목에 「(키 확인 필요)」가 붙고 메시지 바로
   알립니다. 항목을 막지는 않으며, 네트워크 오류·시간 초과는 상태를 바꾸지 않습니다.


카카오 지도 사용법 (미리보기 창)
------------------------------
카카오는 공식 JavaScript SDK 외의 방법(타일 직접 호출 등)을 허용하지 않고
([공식 공지](https://devtalk.kakao.com/t/api-daumcdn-net/152465)), 지도를 QGIS
레이어로 쓰는 것도 약관상 안 됩니다. 그래서 카카오 지도는 **「미리보기」 창 안에서만**,
공식 SDK 가 그리는 그대로(카카오 로고·저작권 표시 유지) 보여 줍니다. 사용자 본인의 키가 필요합니다.

1. [카카오 개발자 콘솔](https://developers.kakao.com/console/app)에서 앱을 만들고
   **플랫폼 키 → JavaScript 키**를 복사합니다.
2. 같은 앱의 **제품 설정 → 카카오맵 → 「사용 설정」** 을 ON 으로 바꿉니다.
3. JavaScript 키의 **JavaScript SDK 도메인**에 `http://localhost:18765` 를 등록합니다
   (포트 번호까지 같아야 합니다. 플러그인은 지도 페이지를 `127.0.0.1` 에서만 열리는 작은 로컬
   서버로 제공합니다. 포트가 이미 쓰이면 키 설정에서 다른 포트를 고르고 그 도메인을 등록하세요).
   **도메인은 포트까지 정확히** 등록해야 합니다(`http://localhost:18765` 와 `http://localhost` 는
   서로 다른 도메인입니다).
   카카오맵 무료 쿼터는 개발자 계정에서 처음 카카오맵을 켠 앱에만 주어지므로, 이미 다른 앱에서
   카카오맵을 켰다면 그 앱의 JavaScript 키에 도메인 `http://localhost:18765` 를 추가해 쓰는 편이
   유리합니다.
4. QGIS 메뉴 `웹 → TMS for Korea → 카카오 지도 → 카카오 JavaScript 키 설정…` 에 키를 넣고
   확인을 누르면 바로 연결 시험을 합니다(도메인 값 복사 버튼 포함).
5. `카카오 지도 → 카카오 지도 미리보기 열기` 또는 미리보기 창의 지도 목록에서 카카오 지도를
   고릅니다. 메인 지도의 중심·축척을 따라가며, 현재 한 화면의 JPG 저장과 범위 KML 복사를 쓸 수
   있습니다. 「레이어 추가」는 약관상 막혀 있습니다.
6. 키가 거부되면(키 오류·도메인 미등록·서비스 꺼짐) 「(키 확인 필요)」 표시와 메시지 바로
   알리며 막지는 않습니다. 네트워크 문제는 상태를 바꾸지 않고 화면에만 표시합니다.
7. 키를 지우려면 키 설정 대화상자의 **「키 지우기」** 를 누릅니다(키가 저장돼 있을 때만 활성).
   「저장된 키를 지울까요? 지우면 카카오 지도를 쓸 수 없습니다.」 확인 창에서 확인하면 키와 상태가
   지워지고, 열려 있던 카카오 미리보기는 다른 지도로 바뀌며 임시 서버 포트가 해제됩니다. 취소하면
   아무것도 바뀌지 않습니다(키를 비우고 확인을 눌러도 지워집니다). Azure 키 설정도 같습니다.

> **카카오 지도는 미리보기 전용입니다.** 약관상 QGIS 레이어로는 추가할 수 없고 미리보기 창에서만
> 볼 수 있습니다. 미리보기 창에서 카카오 지도를 고르면 지도 위쪽 안내 줄에 항상
> 「카카오 지도: 미리보기 전용(레이어 추가 불가)」가 표시되고, 「카카오 지도 미리보기 열기」 메뉴
> 툴팁·키 설정 대화상자에도 같은 안내가 있습니다.
>
> **국내 지역만 제공됩니다.** 본 지도의 중심이 국내 범위(경도 124~132°, 위도 33~38.7° 의 단순
> 사각형; 독도·마라도·백령도 포함) 밖이면 안내 줄에 「카카오 지도는 국내 지역만 제공됩니다」가
> 덧붙고(지적편집도는 「지적편집도는 국내 용도지역만 표시됩니다」도), 국내로 돌아오면 사라집니다.
> 사각형이라 국경 근처(쓰시마·북한 일부 등)는 국내로 판정될 수 있는 단순 안내입니다.

웹 엔진이 필요합니다(QGIS 4.x: QtWebEngine, QGIS 3.x Windows: QtWebKit). 없는 환경에서는
「이 환경에서는 카카오 지도를 쓸 수 없습니다」 안내만 표시합니다. 일반지도·스카이뷰·하이브리드는
SDK 기본 지도 종류이고, 지형도(산지 음영)와 지적편집도(용도지역 등 구분)는 SDK 가 제공하는
오버레이를 일반지도 위에 얹어 보여 줍니다. 카카오 지도는 정해진 축척 단계(레벨 1~14)만 있어,
메인 지도와 가장 가까운 단계로 맞춥니다.


지원되지 않는 지도 / 연기된 지도
------------------------------
| 지도 | 상태 | 사유 |
|---|---|---|
| 카카오 지도의 QGIS 레이어 방식 | **불가** | 타일 직접 호출은 불허, daumcdn.net 제공은 2026-11-30 종료([공식 공지](https://devtalk.kakao.com/t/api-daumcdn-net/152465)). SDK 화면을 캡처해 레이어로 쓰는 것도 약관 근거가 없어 하지 않습니다. 대신 미리보기 창에서 공식 SDK 로 표시합니다(위 안내) |
| Google 지도 | 범위 외 | Google Maps Tile API는 session-token + 결제 등록이 강제되어 정적 XYZ URI 방식과 호환 불가. 비공식 `mt0-mt3` 엔드포인트는 ToS 위반 |
| Bing 지도 | Azure 지도로 대체됨 | Microsoft가 Bing Maps for Enterprise 신규 키 발급을 2024-06-30 종료. 후속 Azure Maps로 v4.1.0부터 통합 |
| NGII (국토지리정보원) | 연기 | 비표준 EPSG:5179 타일 스킴 사용. GDAL TMS minidriver의 역방향 zoom 미지원이 블로커. 향후 phase에서 재시도 |
| Mango | 연기 | 업스트림 서버 응답 없음(ECONNREFUSED). 서버 복귀 시 재등록 가능 |


마이그레이션 기록
------------------------------
QGIS 3.x → 4.x 포팅의 전체 기록(목적, 계획, 단계별 실행 로그, 핫픽스, 회고,
향후 로드맵)은 [MIGRATION.md](MIGRATION.md)에 정리되어 있습니다.


공식 플러그인 저장소
------------------------------
 - http://plugins.qgis.org/plugins/tmsforkorea/


관련 프로젝트
------------------------------
 - 본 플러그인은 [qgis-openlayers-plugin](https://github.com/sourcepole/qgis-openlayers-plugin)에서 fork되었습니다.


라이선스
----------
GNU General Public License v2 또는 그 이후 버전 (FSF). 자유롭게 재배포 및 수정
가능합니다.


스크린샷
---------
![screenshot](https://github.com/mapplus/qgis-tmsforkorea-plugin/blob/master/images/tmsforkorea_overview.png?width=800)


---

For English users
------------------------------
This is a QGIS plugin that exposes Korean and international XYZ map tile
services (VWorld, Naver, OpenStreetMap, Azure Maps) inside the QGIS layer
panel. It is the rewritten successor of the legacy tmsforkorea plugin and
runs on QGIS 3.40 LTR or later (Qt5) as well as QGIS 4.x (Qt6); the
WebKit-based renderer was replaced with native XYZ tile providers. The
3.0.5 "Preview" (OpenLayers Overview) window was QtWebKit-based; it is
re-implemented without QtWebKit and provided again (Web > TMS for Korea >
Preview, closed by default).

Azure Maps requires a user-supplied subscription key (free S0 tier
available). Kakao Maps is shown only inside the Preview window through
Kakao's official JavaScript SDK (logo and copyright untouched): Kakao does
not allow calling map tiles directly or using its map as a QGIS layer, and
ends daumcdn.net tile delivery on 2026-11-30. You need your own Kakao
JavaScript key, the Kakao Map service switched on for the app, and the web
domain http://localhost:18765 registered (the plugin serves the map page from
a small local server bound to 127.0.0.1; the port is configurable). Keys of
both services have a state (unset / ok / "check key"); saving a key runs a
connection test, a rejected key is flagged but never blocks the menu, and a
"키 지우기" (clear key) button in the key dialogs removes a stored key after a
confirmation. Kakao Maps is preview-only (not addable as a QGIS layer); the
Preview window says so on a standing line and, when the centre of the main
map is outside Korea, that Kakao Maps covers Korea only.
See [MIGRATION.md](MIGRATION.md) for the full porting record.
