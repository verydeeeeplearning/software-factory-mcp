# Discord 다중 사용자 채팅과 호출자 신원 설계 초안 (council 검토용)

작성일: 2026-10-03
상태: council 검토 완료, 결정은 [decision-packet.json](decision-packet.json)에 기록
근거 묶음: [evidence-pack.json](evidence-pack.json)

## 1. 결정할 문제

여러 사용자가 Discord에서 Software Factory에 작업을 요청한다. 이때 각 요청은 요청한 사람의 ACP 신원으로 툴게이트를 통과해야 한다. 또한 Software Factory 엔진도 같은 사람을 principal로 구분해야 위임과 승인을 사람별로 적용할 수 있다. 따라서 이 결정은 3가지 질문으로 구성된다.

| 질문 | 내용 |
|---|---|
| Q-C | Discord 메시지를 어느 구성 요소가 받아서 ACP로 전달하는가 |
| Q-K | Discord 사용자를 ACP 계정(Keycloak 사람)과 어떻게 연결하는가 |
| Q-F | ACP 툴게이트가 확인한 호출자를 Software Factory 엔진에 어떻게 전달하는가 |

## 2. 전제 사실

- Hermes는 MCP 호출에 도구 이름과 인자만 전달하므로, 공유 Hermes 봇으로는 사람별 신원을 구분할 수 없다(ep-hermes-1, ep-hermes-2).
- ACP ADR-0013 D-1은 채팅을 ACP 서버 안의 자체 루프로 구현하고, 호출마다 그 사람의 `mcpToken`으로 툴게이트를 통과하게 정했다(ep-acp-1).
- Discord는 봇에게 보낸 DM의 메시지 내용을 privileged intent 없이 제공한다(ep-discord-1).
- Discord OAuth2 `identify` 범위로 사용자의 Discord ID를 확인할 수 있다(ep-discord-2).
- 툴게이트(`tool_pre_invoke`)는 호출 데이터를 바꾼 `modified_payload`를 반환할 수 있다(ep-acp-4). 반면 ContextForge가 바뀐 헤더를 상위 MCP 서버까지 전달하는지는 확인하지 못했다(ep-open-1).
- 현재 실사용자는 없고, 채팅 파일럿은 운영자 1명이다(ep-behavior-1).

## 3. 후보

### 3.1 Q-C: Discord 연결 구성 요소

| 후보 | 구성 | 장점 | 약점 |
|---|---|---|---|
| C1 | ACP compose에 Discord 연결 서비스(`mypaiso-discord`)를 추가한다. 이 서비스는 Discord 게이트웨이에 외부로 나가는 websocket으로 연결하고, DM만 받는다. 메시지는 연결된 ACP 사람의 채팅 턴으로 ACP 채팅 루프에 전달한다 | 들어오는 공개 경로가 없다. 기존 채팅 루프, 툴게이트, 승인 경로를 그대로 쓴다 | 새 상시 실행 서비스와 Discord 봇 토큰 관리가 추가된다 |
| C2 | Discord Interactions(슬래시 명령) HTTPS 엔드포인트를 Caddy와 Funnel로 공개하고 ed25519 서명을 검증한다 | 상시 websocket이 필요 없다 | 들어오는 공개 경로가 추가된다. 슬래시 명령 형식이라 자유 대화가 어렵다 |
| C3 | 사람마다 Hermes 컨테이너와 Discord 봇을 둔다(ADR-0013 O2) | OS 경계로 사람을 분리한다 | 사람마다 봇과 토큰이 필요하다. 메모리 상한과 시작 지연 근거가 부족하다 |
| C4 | 공유 Hermes Discord 봇 하나를 둔다 | 구현이 가장 적다 | 사람별 신원이 사라진다(ep-hermes-2). ADR-0013 D-2와 충돌한다. 기준선으로만 둔다 |

### 3.2 Q-K: 계정 연결

| 후보 | 방식 | 장점 | 약점 |
|---|---|---|---|
| K1 | ACP 웹(Keycloak, TOTP 로그인 상태)에서 Discord OAuth2 `identify` 인가를 받아 Discord ID를 사람에게 연결한다. 연결은 1:1이고, 해제와 감사 기록을 남긴다 | 소유 확인을 Discord가 한다. 사용자가 입력하는 값이 없다 | Discord OAuth 앱과 리디렉션 경로가 필요하다 |
| K2 | 봇이 DM으로 일회용 코드를 보내고, 사용자가 ACP 웹에 입력한다 | OAuth 앱이 필요 없다 | 코드 유출이나 다른 사람 화면 입력 같은 사회공학 경로가 생긴다 |
| K3 | Discord 이메일과 ACP 이메일을 맞춘다 | 단순하다 | `identify`만으로는 이메일을 받지 못하고, 이메일 범위를 추가해도 소유 확인 수준이 다르다. 기각 후보 |

### 3.3 Q-F: Software Factory 호출자 신원

| 후보 | 방식 | 장점 | 약점 |
|---|---|---|---|
| F1 | 툴게이트가 허용한 호출에 단기 서명 호출자 단언을 헤더로 추가한다. 단언은 ACP 서명키 JWT이고, 대상은 `mcp-factory`, 주체는 사람 ID, 회차 ID를 포함하며 60초 후 만료되고 재사용을 막는 ID를 가진다. 브리지가 서명을 검증하고, 엔진은 브리지 principal에서 온 호출에서만 이 값을 받아 사람별 principal로 연결한다 | 사람별 위임, 승인, 감사가 엔진에도 남는다 | ContextForge의 헤더 전달을 실측해야 한다(ep-open-1). 서명키 관리가 추가된다 |
| F2 | 현재처럼 브리지 principal 하나로 처리한다 | 추가 구현이 없다 | 엔진은 요청자를 구분하지 못하므로, 사람별 위임과 승인을 적용할 수 없다 |
| F3 | 사람마다 origin 토큰과 브리지 principal을 둔다 | 서명 검증이 필요 없다 | 사람 수만큼 토큰과 게이트웨이 등록이 늘어난다 |

## 4. 작성자 권고(검토 대상)

C1, K1, F1 조합을 권고한다. 단, 다음 제약을 둔다.

- 1단계는 DM만 받는다. 서버 채널 메시지는 다른 사람에게 보이므로 1단계에서 제외한다.
- 채팅 도구 허용 목록에 Software Factory 읽기 도구(`factory_doctor`, `factory_status`, `factory_evidence`)를 추가한다. 쓰기 도구(`factory_plan`, `factory_start`, `factory_cancel`, `factory_resume`)는 기존 `tool_approval`과 확인 카드 방식을 우회하지 않는다. Discord에서는 확인 카드를 버튼 메시지로 보여 주고, 같은 Discord 사용자가 누른 경우에만 확정한다.
- 연결되지 않은 Discord 사용자의 메시지에는 연결 안내만 보내고, 모델과 도구를 호출하지 않는다.
- F1의 헤더 전달이 실측으로 확인되기 전에는, Software Factory 쓰기 도구를 Discord 경로에 열지 않는다.
- 모든 기능은 스위치로 켜고, 기본값은 꺼짐이다.

## 5. 열린 질문

- ContextForge가 `modified_payload`의 헤더를 상위 MCP 서버로 전달하는가(ep-open-1)
- Discord 확인 버튼 상호작용이 게이트웨이 websocket으로 들어올 때 누른 사람의 ID를 신뢰할 수 있는가(ep-open-2)
- 사용자 규모와 Discord 서버 운영 방식(조직 서버 1개인지)
