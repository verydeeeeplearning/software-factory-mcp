# ADR: ACP 게이트웨이 위에서 Software Factory 실행

상태: 제안. 구현은 [구현 계획](../plans/PLAN_acp-integration.md)의 단계별 품질 기준을 통과한 뒤에만 운영에 적용한다.
작성일: 2026-10-03
결정 근거: 2026-10-03 사용자 결정 3건(ACP 위 실행, 메신저 채팅 UI, 지정 저장소 전체 선택)

## 1. 맥락

Software Factory는 현재 stdio MCP 서버(`factory-mcp`)로 도구 7개를 제공한다. 또한 MCP 어댑터는 로컬 IPC로 엔진에 연결하고, 엔진은 OS가 확인한 peer UID로 호출자 principal을 정한다. 따라서 현재 설치 방식은 Hermes 프로필에 `software_factory` 항목을 직접 등록하는 구조다. 반면 이 구조에서는 조직의 도구 권한, 예산, 호출 기록을 관리하는 ACP(마이파이소 ACP)를 거치지 않는다.

ACP는 조직 예산 아래에서 사람과 AI 에이전트의 도구 사용을 통제하고 기록하는 콘솔이다. 모든 MCP 도구 호출은 ContextForge 게이트웨이의 툴게이트(`tool_pre_invoke`) 한 지점에서 권한을 판단하고 `tool_call_event`에 기록된다. 툴게이트는 mcpToken의 회차 클레임으로 `agent_run`을 다시 조회하고, 클레임이 없으면 토큰의 이메일로 사람 직접 호출을 판정한다(ACP `mypaiso/gateway/plugin.py` `_identify_sync`). 또한 판단에 실패하면 호출을 차단한다(fail-closed).

ACP에서 Hermes의 범위는 제한되어 있다. 먼저 ACP ADR-0013 D-2는 다중 사용자 경로에 Hermes를 넣지 않는다. 다음으로 2026-10-02 council 결정 H는 실행기에서 Hermes로 위임하는 기능과 회차 신원 구현을 보류했고, 보류 기간에는 Hermes MCP 목록을 비워 두도록 정했다. 마지막으로 운영 중인 Hermes 컨테이너는 API 서버만 켜져 있고 도구는 todo뿐이다.

Hermes 소스(로컬 설치본 v0.21.5, 2026-09-24 빌드)에서 다음 사실을 확인했다.

| 사실 | 근거 | 결과 |
|---|---|---|
| Telegram, Slack, Discord, Microsoft Teams, Matrix, Signal, WhatsApp, LINE, Email 등 20개 이상의 메신저를 지원한다 | `gateway/config.py` `Platform`, `plugins/platforms/` | 메신저 채팅 UI는 기술적으로 가능하다 |
| 메신저별 허용 사용자 목록과 DM 페어링을 설정할 수 있다 | `gateway/authz_mixin.py`, `gateway/pairing.py` | 채팅 사용자를 1명으로 제한할 수 있다 |
| MCP 도구 호출에는 도구 이름과 인자만 전달된다 | `tools/mcp_tool_handlers.py:394` | 채팅 사용자의 신원이 MCP 서버에 전달되지 않는다 |
| 채널별 설정은 모델, 공급자, 시스템 프롬프트만 바꾼다 | `gateway/config.py` `ChannelOverride` | 사람별로 도구나 MCP 연결을 다르게 줄 수 없다 |
| Telegram 어댑터는 외부로 나가는 polling 방식으로 메시지를 받는다 | `plugins/platforms/telegram/adapter.py` | 컨테이너에 들어오는 포트를 열 필요가 없다 |

## 2. 결정

| 번호 | 결정 | 내용 |
|---|---|---|
| D-1 | 통제 지점 | 운영 환경에서는 Software Factory 도구를 ACP ContextForge 게이트웨이 뒤의 MCP 서버로만 제공한다. 따라서 모든 `factory_*` 호출은 툴게이트의 권한 판단과 호출 기록을 거친다. 반면 Hermes 프로필 직접 등록(`opsctl hermes-register`)은 개발 모드 전용으로 남긴다. |
| D-2 | HTTP 연결 계층 | 새 실행 명령 `factory-bridge`가 streamable HTTP MCP 서버로 같은 도구 7개를 제공한다. 브리지는 ACP 게이트웨이가 보내는 서버별 origin 토큰으로 호출자를 인증하고, 엔진에는 기존 로컬 IPC 클라이언트로 연결한다. 또한 도구 정의는 stdio 서버와 같은 코드를 사용해서 두 경로의 도구 목록이 달라지지 않게 한다. |
| D-3 | 신원 1단계 | 브리지는 별도 OS 사용자로 실행하고, 엔진 설정의 `principals`에서 해당 peer UID를 principal 하나(예: `acp-gateway`)로 연결한다. 따라서 1단계에서는 ACP를 거친 모든 호출이 이 principal로 처리된다. 호출한 사람과 자동 실행의 구분은 ACP `tool_call_event`가 기록의 원본이고, Software Factory는 검증할 수 없는 호출자 정보를 인자로 받지 않는다. |
| D-4 | 신원 2단계 | 사용자가 2명 이상이 되면 ACP가 호출자 정보를 서명해서 전달하고, 브리지가 서명을 검증한 뒤 엔진에 실제 호출자 principal을 넘기는 방식을 별도 ADR로 결정한다. 엔진은 이 값을 브리지 principal에서 온 호출에서만 받아들인다. |
| D-5 | 채팅 UI 단계 | 단기(방식 A)에는 ACP의 Hermes 컨테이너에 Telegram을 켜고, 허용 사용자를 운영자 1명으로 제한한다. Hermes는 Software Factory 도구만 담은 ACP 가상 서버 하나에 연결한다. 반면 사용자가 2명 이상이 되면 방식 C로 전환한다. 방식 C는 ACP 채팅 루프에 메신저 연결을 추가하고, 메신저 사용자 ID를 ACP 계정과 연결해서 호출마다 본인 mcpToken을 사용하는 구조다. |
| D-6 | 대상 저장소 | 엔진에 등록된 모든 프로젝트를 `project_id`로 선택할 수 있다. 또한 저장소를 추가할 때 엔진을 재시작하지 않도록, 운영자 명령으로 프로젝트 목록을 다시 읽는다. 다시 읽을 때는 모든 프로젝트 파일을 먼저 검증하고, 하나라도 실패하면 기존 목록을 유지한다. |
| D-7 | 저장소별 자동화 수준 | 저장소마다 자동화 수준을 기록할 자리를 두고, 기본값은 Draft PR까지(수준 0)로 한다. 저장소 규칙이 사람의 병합을 요구하면 수준 0으로 고정한다. 예를 들어 ACP 저장소는 AGENTS.md 규칙 11에 따라 수준 0이다. 자동 병합 같은 높은 수준의 동작은 별도 ADR에서 결정한다. |
| D-8 | 응답 시간 | ACP 게이트웨이는 도구 호출 하나를 60초에 끊는다(ACP ADR-0010 D-19). 따라서 모든 `factory_*` 도구는 작업을 큐에 넣고 즉시 응답하는 현재 구조를 유지하고, 오래 걸리는 작업은 `factory_status`로 조회한다. 현재 `factory_plan`과 `factory_start`는 Job을 큐에 넣고 바로 응답한다(`src/opsctl/engine.py` `factory_plan`, `factory_start`). |
| D-9 | 배치 | 엔진과 브리지는 Mac mini 호스트에서 서로 다른 비root 사용자로 launchd가 실행한다. 반면 ACP는 Colima VM 안의 compose 스택으로 실행된다. 따라서 브리지는 VM에서만 접근할 수 있는 주소로 열고, 외부 공개 주소에는 열지 않는다. |

## 3. 검토한 대안

| 대안 | 판정 | 사유 |
|---|---|---|
| Hermes 프로필에 직접 등록하는 현재 방식 유지 | 기각 | ACP의 권한 판단, 예산, 호출 기록을 거치지 않으므로 D-1과 맞지 않는다. |
| 엔진을 ACP 컨테이너 안에서 실행 | 기각 | 작업자 격리와 GitHub App 자격 분리가 엔진의 호스트 사용자 경계에 의존한다. 또한 ACP 이미지에 작업자 CLI와 자격을 넣어야 하므로 ACP의 공격 범위가 넓어진다. |
| 브리지를 ACP compose 안의 컨테이너로 실행 | 보류 | 엔진의 Unix 소켓을 VM 경계 너머로 공유할 수 있는지 확인하지 못했다. 공유가 실측으로 확인되면 다시 검토한다. |
| Hermes 사용자별 프로필이나 컨테이너(ACP ADR-0013 O1, O2) | 보류 | O1은 ACP council에서 거부되었고, O2는 메모리와 시작 지연 근거가 부족하다. |
| 메신저 사용자 ID를 도구 인자로 전달 | 기각 | 모델이 채우는 인자는 위조할 수 있으므로 신원 근거가 될 수 없다. |

## 4. 결과

- **바뀌는 것**: 운영 설치에 `factory-bridge`와 브리지 전용 OS 사용자가 추가된다. 또한 엔진에 프로젝트 목록 재적재 명령이 추가되고, 프로젝트 파일에 자동화 수준 항목이 추가된다.
- **바뀌지 않는 것**: 도구 7개의 이름과 입력 형식, 엔진의 Job 상태 전이, 위임과 GitHub 승인 규칙은 그대로 유지한다.
- **ACP 쪽 변경**: ACP 저장소의 변경은 ACP 작업 방식에 따라 T- 스펙으로 제안한다. 초안은 [ACP T- 스펙 초안](../acp/T-013_소프트웨어_팩토리_연동_초안.md)이고, ACP 저장소 반영은 사람이 승인한 뒤 ACP 쪽에서 진행한다.
- **검사**: 브리지 인증, 도구 목록 일치, 응답 시간, 재적재 원자성은 단위 시험과 통합 시험으로 확인한다. ACP와 Telegram 연결은 orchard에서 운영자가 실측한다.

## 5. 위험

| 위험 | 영향 | 대응 |
|---|---|---|
| 1단계에서는 Software Factory가 실제 호출자를 구분하지 못한다 | 엔진 감사 기록만으로는 누가 요청했는지 알 수 없다 | ACP `tool_call_event`를 원본으로 삼고, 사용자가 2명 이상이 되기 전에 D-4를 결정한다. |
| 방식 A의 Hermes 토큰이 유출된다 | 토큰 권한 범위 안의 모든 ACP 도구를 호출할 수 있다 | 토큰을 Software Factory 가상 서버로만 제한할 수 있는지 먼저 확인한다. 제한할 수 없으면 Software Factory 도구 권한만 가진 전용 계정을 사용한다(ACP T- 초안 열린 질문). |
| 브리지 origin 토큰이 유출된다 | ACP 툴게이트를 거치지 않고 브리지를 직접 호출할 수 있다 | 브리지를 VM 전용 주소에만 열고, 토큰 파일 권한을 0600으로 제한하고, 회전 절차를 둔다. |
| Hermes 실행 승인 버튼을 ACP 도구 승인으로 오인한다 | 승인 절차를 건너뛰었다고 잘못 판단할 수 있다 | Hermes 승인 모드는 manual과 deny를 유지하고, 도구 승인은 ACP `tool_approval`만 사용한다고 운영 문서에 명시한다. |

## 6. 되돌리는 방법

- 브리지를 중지하고 ACP 게이트웨이에서 Software Factory 서버 항목을 비활성화하면 ACP 경로가 닫힌다. 엔진 상태와 Job 기록은 바뀌지 않는다.
- 프로젝트 재적재 명령을 사용하지 않으면 기존 방식대로 엔진을 재시작해서 프로젝트 목록을 반영할 수 있다.
- 자동화 수준 항목은 기본값이 수준 0이므로, 항목을 제거해도 현재 동작과 같다.

## 7. 열린 질문

- Colima VM 안의 컨테이너에서 호스트의 브리지에 접근하는 주소(예: `host.lima.internal`)와, 그 주소를 VM에서만 열 수 있는지는 orchard에서 실측해야 한다.
- ContextForge가 발급하는 토큰을 특정 가상 서버로 제한할 수 있는지 확인하지 못했다.
- ACP의 운영 Hermes 이미지(v2026.9.14, Hermes 0.21.3)에 Telegram 어댑터가 포함되어 있는지는 이미지에서 확인해야 한다. 이번 확인은 로컬 설치본 0.21.5 기준이다.
- ACP T- 번호(T-013)와 ADR 번호(ADR-0016)는 ACP 저장소의 다른 브랜치가 먼저 사용했는지 확인하지 못했다.
