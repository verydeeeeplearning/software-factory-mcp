# Hermes MCP 개발 자동화 구현 계획

> 상태: 구현 승인 v0.1 · 사용자 요청으로 중단
> 작성일: 2026-10-02 · 사용자 시간대 Asia/Seoul  
> 기준 설계: Proposed v0.3, 2026-10-02  
> 첫 릴리스: M0~M2, 단일 프로젝트와 단일 coding worker  
> 이 문서의 파일·명령·검증 결과는 계획이다. 현재 구현 완료 또는 실행 시험 통과를 뜻하지 않는다.
> 실제 구현과 검증 상태: [implementation-progress.md](../../docs/implementation-progress.md).

최초 인증과 프로젝트 등록 후 Hermes에서 작업을 요청하면, 대화를 종료해도 작업이 유지되고 Draft PR·독립 CI 결과·검증 증거를 조회할 수 있는 서비스를 만든다. 개발 Job과 실제 배포 Release는 별도로 관리한다. 첫 릴리스 이후에 다인 승인·병렬 구현·배포·장애 대응·평가 기반 개선을 순서대로 추가한다.

## 1. 계획 근거와 현재 출발점

### 1.1 기준 문서

아래 D 번호는 작업표의 근거 참조다. 줄 번호는 이번 계획 작성 시점의 v0.3 원문 기준이며, 해당 설계가 변경되면 함께 갱신한다.

| 참조 | 근거 |
|---|---|
| D01 | [목표와 비목표](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:30>) |
| D02 | [MCP 역할과 프로세스 수명](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:83>) |
| D03 | [일곱 MCP 도구 계약](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:100>) |
| D04 | [비동기 접수와 알림](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:120>) |
| D05 | [설치와 프로젝트 연결](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:128>) |
| D06 | [신원과 승인](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:181>) |
| D07 | [배포 gate의 기능 제약](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:259>) |
| D08 | [manifest와 잠금](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:326>) |
| D09 | [프로젝트 설정 분리](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:375>) |
| D10 | [worker와 인증 계약](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:387>) |
| D11 | [Job·Task·Run·Release](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:431>) |
| D12 | [영속 상태·멱등 처리·재개](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:468>) |
| D13 | [검증 증거](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:493>) |
| D14 | [장애 재현과 수정 PR](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:525>) |
| D15 | [서비스와 백업](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:592>) |
| D16 | [보안과 호스트 권한](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:613>) |
| D17 | [제품 검증과 개선](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:658>) |
| D18 | [비용과 사용 한도](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:699>) |
| D19 | [M0~M6 순서와 인수 기준](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:762>) |
| D20 | [구현 전 미확정 결정](<C:/Users/aquap/Desktop/자동화 파이프라인/INTERNAL_DEVELOPMENT_AUTOMATION_SYSTEM_DESIGN (1).md:865>) |

### 1.2 실제 확인된 환경

2026-10-02 읽기 전용 조사 결과다. 계정 credential과 기존 설정 내용은 열람하지 않았다.

| 항목 | 확인 결과 | 계획에 미치는 영향 |
|---|---|---|
| 작업 폴더 | `C:\Users\aquap\Desktop\Software Factory MCP`에는 `.web/_verify`의 문서 검증 자료만 존재 | 신규 Python 패키지부터 구현 |
| 기존 구현 | `.git`, `pyproject.toml`, 소스, 설치된 `opsctl` 없음 | 설계의 “기존 opsctl 재사용”은 현재 코드 재사용으로 산정하지 않음 |
| 로컬 지침 | 작업 폴더와 확인한 상위 경로에 `AGENTS.md` 없음 | 첫 구현 때 당시 지침을 다시 확인 |
| Hermes | `C:\Users\aquap\hermes-cal\bin\hermes.exe`, `v0.21.5+3698.g6f7a799 (2026.9.24)` | 이 설치본의 MCP 호환성을 별도 시험 |
| Hermes 설정 | `C:\Users\aquap\hermes-cal\config.yaml` 존재, 기본 `.hermes` 경로는 없음 | 활성 설정 경로를 확인하고 기존 파일을 보존 |
| Codex | `codex-cli 0.157.1`, `codex exec --help` 확인 | 비대화형 CLI adapter의 첫 후보 |
| 기본 도구 | Python 3.12.10, uv 0.12.0, Node v22.20.0, Git·Claude CLI 경로 존재 | Python 개발 가능. 실제 로그인과 대상 Mac 실행은 미검증 |
| 운영 대상 | 설계의 Mac mini·macOS·Colima·launchd는 이번 세션에서 접근하지 않음 | Windows 시험과 Mac 운영 인수를 구분 |
| Store OS | 작업 폴더 안에는 제품 소스 없음 | 실제 remote·계약·CI·테스트 명령은 PF-09에서 연결 |

다른 저장소에 `opsctl` 코드가 있으면 PF-00에서 읽기 전용 재사용 평가를 하고 작업량을 줄인다. 그 전에는 새 구현으로 추정한다. 기존 Hermes를 재설치하거나 설정 전체를 덮어쓰는 절차를 계획에 넣지 않는다.

### 1.3 범위와 개발 가정

- 개발은 현재 Windows에서 공통 Python 로직·MCP 계약·DB·가짜 worker 시험까지 가능하다.
- 첫 운영 지원은 설계대로 Mac mini다. Unix socket, launchd, Colima, 실제 credential 격리는 Mac에서 인수한다.
- 최초 worker는 공식 Codex CLI를 기본 후보로 한다. PF-02에서 지원되는 구독 인증·비대화형 실행·격리를 확인하지 못하면 최초 worker 선택을 공식 Claude Code로 변경하고 결정 기록을 남긴다.
- Store OS 이전에 작은 자동화 전용 시험 저장소로 구현·회귀 테스트·Draft PR을 관통시킨다. 제품 저장소 연결은 검증된 설정을 사용한다.
- 첫 릴리스는 단일 등록 운영자만 허용한다. 여러 채팅 사용자를 같은 service principal로 공동 승인 처리하지 않는다.
- 원격 HTTP 서비스, 별도 LangGraph, Prime wrapper, 자동 배포, 웹 대시보드, plugin SDK는 첫 릴리스에 포함하지 않는다. 근거: D01·D02·D10·D19.

## 2. 구현 결정과 출시 전 관문

### 2.1 기본 구현 선택

아래는 계획에서 제안하는 구현 선택이다. 실제 설치 버전과 코드가 이미 존재한다는 주장과 구분한다.

| 분야 | 선택 | 이유와 검증 |
|---|---|---|
| 패키지 | Python 3.12 기준, `src/opsctl`, uv lock | 현재 개발 도구와 호환되는 한 개 패키지 |
| MCP | 공식 Python MCP SDK | 프로토콜·도구 schema·stdio를 직접 구현하지 않음. Hermes 설치본과 호환되는 릴리스 고정 |
| 엔진 | 단일 `asyncio` 서비스 | dispatch·watchdog·outbox를 한 서비스에서 관리 |
| 로컬 IPC | macOS Unix domain socket | 파일 권한과 OS 신원으로 client를 확인. 외부 HTTP 프레임워크 불필요 |
| DB | Python `sqlite3`, WAL, 명시 SQL migration | Redis·Celery·ORM 없이 영속 실행 상태 유지 |
| 자료 검증 | Pydantic 모델과 공식 MCP schema 생성 | 외부 입력·설정·worker 결과의 신뢰 경계 검증 |
| 설정 | YAML safe loader, 검증된 typed config | 설계·기존 Hermes 형식을 유지하며 임의 object 생성 금지 |
| GitHub | HTTP client와 GitHub App installation token | 필요한 REST endpoint만 사용. SDK 계층·공용 저장소 인터페이스는 추가하지 않음 |
| JWT | 검증된 JWT/crypto 라이브러리 | GitHub App 서명·암호 알고리즘을 직접 구현하지 않음 |
| worker 실행 | `subprocess` 인자 배열, stdin prompt, process supervisor | shell 문자열 결합·무한 대기·stdout 유실 방지 |
| 시험 | 표준 `unittest` 중심, 좁은 integration fixture | 별도 팀 테스트 플랫폼 없이 상태·권한·복구 경로 검증 |
| 관측 | 구조화 stderr 로그 + evidence + 상태 조회 | Langfuse는 실제 인스턴스 준비 후 연결 |

직접 사용하는 의존성만 manifest에 명시한다. 초기 후보는 `mcp`, `pydantic`, YAML loader, `httpx`, JWT/crypto 라이브러리다. 구체 버전·지원 API는 PF-04에서 호환 시험 후 lock하며 “latest”를 실행 시 자동 다운로드하지 않는다. 테스트 fake worker는 제품 실행 설정에서 선택할 수 없게 한다.

공식 MCP SDK가 stdio와 도구 선언을 제공한다는 근거는 [공식 Python SDK](https://github.com/modelcontextprotocol/python-sdk)다. SDK 주요 버전과 Hermes 설치본의 protocol 협상을 직접 시험해 고정한다. 프로토콜 stdout에 일반 로그를 출력하지 않는 원칙은 [MCP 서버 가이드](https://modelcontextprotocol.io/docs/develop/build-server)에 따른다.

### 2.2 미확정 항목을 처리하는 순서

| 관문 | 확정할 내용 | 통과 증거 | 미통과 시 허용되는 작업 |
|---|---|---|---|
| G0 계정과 호환성 | 실제 Hermes provider·활성 profile·subscription-only 경로, coding CLI 인증 | 버전·인증 유형·결제 경로·정제된 smoke 결과 | DB·schema·fake worker 구현. 실제 모델 호출과 연결 완료 표시는 보류 |
| G1 격리 | Mac 전용 계정·socket 권한·sandbox Git layout·credential 공급 | 허용 경로 읽기/쓰기 성공, 금지 경로·write token 접근 실패 | 로컬 deterministic 시험. 실제 제품 코드 worker 실행 보류 |
| G2 프로젝트 권한 | Store OS remote·base·계약·test command·위임 범위·GitHub App 권한 | 등록 설정 digest·인증된 승인 기록 | 시험 저장소 사용. 제품 저장소 시작·push는 보류 |
| G3 첫 릴리스 | 기능·취소·응답 유실·복원·설정 보존 시험 | 인수 18항목과 이 계획의 S01~S20 결과 | 기능 시연 가능, 운영 릴리스 표시는 보류 |
| G4 production | 저장소 플랜·역할별 승인·credential 발급 경계 | 한 명·만료·다른 SHA·workflow 우회 모두 거부 | 개발 자동화 사용, 새 자동 production 배포는 비활성 |

관문 대기 중에는 비의존 작업을 진행한다. 사용자 로그인·결제·외부 App 설치가 필요한 시점에는 구체적인 설정과 영향 범위를 준비한 뒤 필요한 사람 행동을 요청한다. 설계 문서에 승인표가 존재한다는 이유로 실제 권한이 적용됐다고 간주하지 않는다. 근거: D05·D06·D07·D16·D18·D20.

## 3. 코드와 운영 파일 배치

아래 경로는 앞으로 만들 파일이다. 이번 작업은 계획 수립이며 소스·서비스를 생성하지 않는다. 기능이 생기는 단계에 필요한 파일만 추가한다.

```text
Software Factory MCP/
  pyproject.toml
  uv.lock
  src/opsctl/
    cli.py              # 운영자 doctor·engine·init·stop·backup·restore
    models.py           # 외부 계약·설정·manifest·worker 결과
    config.py           # 프로젝트 등록·digest·safe loader
    state.py            # transaction·version·idempotency·outbox
    engine.py           # dispatch·lease·watchdog·reconcile
    ipc.py              # 제한된 로컬 method와 client
    mcp_server.py       # 일곱 공개 도구의 얇은 adapter
    policy.py           # 신원·위임·승인·scope 검사
    workspace.py        # 자동화 clone·작업별 Git 공간·safe publish
    worker.py           # 단일 CLI 실행·취소·출력 정규화
    evidence.py         # 독립 검증·artifact·redaction
    github.py           # App 인증·Issue·branch·Draft PR·CI 대조
    recovery.py         # resume·일관된 백업·복원
    install.py          # 서비스·Hermes 등록·제거·upgrade
  migrations/           # 단계별 명시 SQL
  projects/
    example.yaml        # secret 없는 템플릿
    store-os.yaml       # 등록 때 생성하는 실제 정책 참조
  deploy/macos/
    agentops.engine.plist
    sandbox-profile.yaml
  tests/
    test_state.py
    test_contracts.py
    test_policy.py
    test_lifecycle.py
    test_publish.py
    test_recovery.py
    test_install.py
    fixtures/           # 소형 repo·위조 입력·정제된 CLI event
  scripts/
    smoke_mcp.py
    accept_macos.py
  docs/
    decisions/          # 확정한 인증·격리·배포 결정만 저장
    runbooks/           # 설치·중지·인증 만료·복원
```

M3에서 실제 두 번째 CLI 구현이 생기면 `worker.py`를 CLI별 module로 나눈다. 처음부터 하나의 구현을 위한 abstract factory·plugin registry를 만들지 않는다. M4 이후 `release.py`, M5 `incidents.py`, M6 `evaluation.py`는 해당 기능을 구현할 때 추가한다. 근거: D08·D09·D10·D15.

운영 파일은 프로젝트 checkout과 별도로 설치한다. 실제 위치는 설치기가 생성한다.

| 위치 역할 | 접근권 | 보존 |
|---|---|---|
| engine config·SQLite·credential 참조 | engine 전용 OS 계정 | 일관된 snapshot과 암호화 백업 |
| Unix socket | 제한된 engine/client 그룹 | 실행 중에만 존재, client에는 DB 권한 없음 |
| 자동화 clone·publish 작업 공간 | engine 계정 | 기준 SHA와 검증된 원격 결과 |
| Run Git 공간·container | 해당 worker만 | 결과·백업 보존 확인 후 정리 |
| artifact | engine 검증 후 조회 API | 결과 SHA·checksum·retention 연계 |
| Hermes profile | Hermes OS 사용자 | 기존 설정·권한·credential을 보존 |

## 4. 첫 릴리스 작업 분해

단위는 engineer-day다. 범위는 계획상의 작업량 가정이며 실제 인증·Mac 접근·외부 승인 대기 시간은 제외한다. 한 사람이 구현과 검증을 전담하는 기준으로 합산한다. 각 작업은 독립된 변경 묶음과 증거를 남긴다.

### 4.1 M0 연결과 안전한 기반

| ID | 구현 내용과 산출물 | 예상 파일 | 선행 작업 | 일수 | 완료 검증 | 근거 |
|---|---|---|---|---:|---|---|
| PF-00 | 환경·외부 코드·계정·대상 Mac·역할 현황표. 확인된 사실과 미확정 입력 목록 | `docs/decisions/environment.md` | 없음 | 0.5~1 | 기존 config·secret을 수정하지 않고 버전·설치 위치 기록 | D05·D20 |
| PF-01 | 기존 Hermes profile의 실제 경로 확인, SDK/프로토콜 호환·도구 탐색·모델 route spike | `docs/decisions/hermes-route.md`, `scripts/smoke_mcp.py` | PF-00 | 1~2 | 설치본에서 doctor 도구 호출, 추가 과금 경로 여부와 지원 인증 기록 | D02·D05·D18 |
| PF-02 | 최초 coding CLI의 구독 인증·stdin prompt·JSON event·종료 코드·timeout spike | `docs/decisions/worker-route.md`, `worker.py` | PF-00·PF-03 | 1~2 | 격리 fixture에서 한 파일 변경·로컬 test·정제된 결과 생성. 인증 만료 분류 | D10·D16 |
| PF-03 | Mac 계정·Colima·private Git 공간·network·credential 공급·권한 spike | `deploy/macos/sandbox-profile.yaml`, `workspace.py` | PF-00 | 1~2 | worker와 Hermes에서 controller key/DB·다른 Run 접근 실패, Git commit 성공 | D08·D15·D16 |
| PF-04 | Python package·세 entrypoint·고정 dependency·기본 CI | `pyproject.toml`, `uv.lock`, `cli.py`, CI workflow | PF-00 | 0.5~1 | clean install에서 import·help·표준 시험 성공, lock 재현 | D02·D05 |
| PF-05 | 일곱 tool 입력·결과·Plan·manifest·worker 결과·config 모델 정의 | `models.py`, `config.py`, `test_contracts.py` | PF-04 | 1~1.5 | 알 수 없는 필드·명령·path·큰 payload 거부, schema와 실제 validation 일치 | D03·D08·D09 |
| PF-06 | 영속 schema·CAS·request key·Run·기본 outbox·transaction | `state.py`, `migrations/001_initial.sql`, `test_state.py` | PF-05 | 1.5~2 | 동시 접수 시 Job 하나, rollback 시 부분 생성 없음, 재시작 후 조회 | D11·D12 |
| PF-07 | 단일 상주 engine·Unix IPC·OS 권한·기본 dispatch·lease | `engine.py`, `ipc.py`, `policy.py`, launchd plist | PF-03·PF-06 | 1.5~2 | 두 client가 같은 DB를 사용, 두 번째 engine dispatch 거부, 허용되지 않은 UID 거부 | D02·D12·D15·D16 |
| PF-08 | 실제 doctor와 status 도구·stdio 연결·structured stderr·기본 health | `mcp_server.py`, `scripts/smoke_mcp.py` | PF-01·PF-07 | 0.5~1 | Hermes에서 health·schema version·blocker 조회, stdout 로그 오염 없음 | D03·D05 |

**M0 산출물:** 실행 가능한 package, 최소 상주 엔진, 실제 doctor/status, 인증·호환·격리 결정 기록. 일곱 도구 전부는 M1에서 완성하며 M0의 부분 탐색을 첫 릴리스 인수로 표시하지 않는다.

### 4.2 M1 승인된 요청에서 Draft PR까지

| ID | 구현 내용과 산출물 | 예상 파일 | 선행 작업 | 일수 | 완료 검증 | 근거 |
|---|---|---|---|---:|---|---|
| PF-09 | 시험 repo와 Store OS 계약 탐색·project 등록·remote/test/path/profile 고정 | `projects/example.yaml`, `config.py`, `workspace.py` | PF-03·PF-05 | 0.5~1 | 실제 repo·base·명령 확인, 잘못된 remote·수정된 config digest 거부 | D08·D09·D20 |
| PF-10 | 비동기 plan Job·분류·수용 기준·의존성·계획 산출물 | `engine.py`, `worker.py`, `mcp_server.py` | PF-02·PF-06·PF-09 | 1~1.5 | 작은 요청은 단일 Task, 모호한 요청은 추가 정보 요구, Plan schema 검증 | D03·D10·D11 |
| PF-11 | App 기본 인증·계획 Issue 게시·단일 운영자 위임·GitHub actor 승인·digest/expiry 검증 | `policy.py`, `github.py`, `test_policy.py` | PF-05·PF-09·PF-10 | 1~2 | 위조 actor·수정 계획·만료·범위 초과 거부, 유효 위임 내 요청 시작 허용 | D06·D12·D16 |
| PF-12 | start의 영속 접수·manifest·worker slot·상태와 기본 idempotency | `state.py`, `engine.py`, `mcp_server.py` | PF-06·PF-10·PF-11 | 1~1.5 | 응답 전에 DB commit, 같은 Plan 중복 start는 기존 Job, 접수 응답 5초 목표 | D03·D04·D12 |
| PF-13 | 실제 CLI supervisor·process/container identity·logs·wall deadline·exit 분류 | `worker.py`, `engine.py`, `test_lifecycle.py` | PF-02·PF-03·PF-12 | 1.5~2 | 정상/실패/무응답/파손 JSON event 처리, stderr/stdout drain·길이 제한 | D10·D12·D16 |
| PF-14 | 독립 test 실행·scope/ancestry/secret 검사·artifact·Evidence packet·조회 | `evidence.py`, `workspace.py`, `mcp_server.py` | PF-09·PF-13 | 1.5~2.5 | 가짜 성공·금지 경로·중간 commit의 secret 차단, 실제 test code·checksum 대조 | D08·D13·D16 |
| PF-15 | GitHub App publish 권한·제한 token·safe branch push·단일 Draft PR·갱신과 결과 대조 | `github.py`, `workspace.py`, `test_publish.py` | PF-11·PF-14 | 1.5~2.5 | 시험 repo에 Draft PR, worker token 없음, token 노출 없음, 같은 SHA 재전송 중복 없음 | D06·D12·D13·D16 |
| PF-16 | result SHA의 GitHub CI·PR 후속 상태 수집, 전체 일곱 도구 연결 | `github.py`, `mcp_server.py`, `test_contracts.py` | PF-15 | 0.5~1 | pending·green·failed·unknown 구분, 다른 SHA의 green을 적용하지 않음 | D03·D11·D13 |

**M1 산출물:** 시험 저장소에서 자연어 요청 → Plan → 승인/위임 → 단일 구현 → 검증 → Draft PR → 독립 CI 결과 조회. 취소·재개 도구의 정상 경로는 이때 구현하고, 장애 조건과 복구 보장은 M2에서 완성·시험한다.

### 4.3 M2 지속 실행과 첫 운영 릴리스

| ID | 구현 내용과 산출물 | 예상 파일 | 선행 작업 | 일수 | 완료 검증 | 근거 |
|---|---|---|---|---:|---|---|
| PF-17 | cancellation intent·dispatch 차단·process group/container 종료·cleanup 확인 | `engine.py`, `worker.py`, `test_lifecycle.py` | PF-13·PF-16 | 1~2 | QUEUED/RUNNING/VERIFYING·quota/block 상태 취소, 종료 후에만 CANCELLED | D03·D12·D16 |
| PF-18 | engine 재시작 reconcile·lease generation·외부 publish 결과 대조·resume | `engine.py`, `recovery.py`, `test_recovery.py` | PF-06·PF-15·PF-17 | 1.5~2.5 | crash window마다 중복 실행 차단, 오래된 worker 결과 거부, 새 Run에 총 시도 유지 | D11·D12·D15 |
| PF-19 | bounded retry·quota·인증 만료·no progress·관측 가능한 usage 표시 | `worker.py`, `engine.py`, `test_lifecycle.py` | PF-13·PF-18 | 1~1.5 | unknown quota 유지, 지원되는 reset만 사용, retry limit 소진 처리 | D10·D18 |
| PF-20 | WAL online snapshot·미전송 commit·artifact·암호화 백업·restore·retention | `recovery.py`, `cli.py`, `test_recovery.py` | PF-14·PF-18 | 1.5~2.5 | 쓰기 중 snapshot 복원, 원격 없는 commit 복구, 손실 구간 표시, 정리 안전성 | D12·D15 |
| PF-21 | outbox·등록된 목적지 알림·전송 retry·status fallback | `engine.py`, `mcp_server.py`, `test_contracts.py` | PF-16·PF-19 | 0.5~1 | 미등록 수신자 거부, 알림 실패가 코드 재실행을 유발하지 않음, cursor로 회수 | D04·D16 |
| PF-22 | macOS install·Hermes profile merge·launchd·uninstall·upgrade·runbook | `install.py`, `deploy/macos/*`, `test_install.py`, runbooks | PF-08·PF-18·PF-20 | 1~1.5 | 재설치 멱등·기존 설정 보존·업그레이드 백업·제거 시 evidence 보존 | D05·D15 |
| PF-23 | 실제 Mac·실제 Hermes·시험 repo 인수, Store OS 첫 제한 작업·릴리스 기록 | `scripts/accept_macos.py`, `docs/runbooks/acceptance.md` | PF-09·PF-16~PF-22 | 2~3 | S01~S20 및 설계 첫 릴리스 18항목의 증거·누락·버전 기록 | D19 |

**M2 산출물:** 버전 고정 package, 설치·복구 runbook, 실환경 인수 보고서, 알려진 한계, 운영 가능한 첫 릴리스. G0~G3 미통과 항목이 있으면 “부분 구현”으로 기록한다.

### 4.4 단계 의존성과 구현 순서

```mermaid
flowchart TD
    A[PF-00 환경 확인] --> B[PF-01/02/03 인증·격리 spike]
    A --> C[PF-04/05 package·계약]
    C --> D[PF-06/07 영속 엔진·IPC]
    B --> D
    D --> E[PF-08 연결·진단]
    B --> F[PF-09 project 등록]
    F --> G[PF-10/11 계획·승인]
    D --> G
    G --> H[PF-12/13 접수·구현]
    H --> I[PF-14/15 검증·Draft PR]
    I --> J[PF-16 CI·일곱 도구]
    J --> K[PF-17/18/19 중지·복구·사용 한도]
    K --> L[PF-20/21/22 백업·알림·설치]
    L --> M[PF-23 Mac 인수·첫 릴리스]
```

dependency를 공유하는 기능은 순서대로 구현한다. 인증 spike 대기 중에는 schema·SQLite·fake worker 시험을 진행할 수 있다. 실제 engine API를 고정하기 전에 MCP adapter와 worker orchestration을 서로 다른 계약으로 병렬 작성하지 않는다.

## 5. 구현 계약 상세

### 5.1 프로세스와 로컬 인증

`factory-mcp`는 Hermes가 실행하는 stdio 프로세스, `factory-engine`은 launchd 아래 상주하는 엔진, `opsctl`은 인증된 운영자 명령이다. 세 entrypoint가 같은 패키지의 로직을 사용한다. MCP adapter가 죽어도 엔진·DB·worker는 남는다. 근거: D02·D05·D15.

Unix socket의 디렉터리·소유자·그룹·mode를 설치 시 제한한다. OS에서 확인한 client identity 또는 별도 보호된 service identity를 등록 운영자에 매핑하며 LLM 입력의 `principal_id`, `role`, `approved`는 받지 않는다. macOS peer identity 확인 방법은 PF-03에서 실제 Python·OS 버전으로 시험한다. 이를 신뢰성 있게 확인하지 못하면 임의 모델 문자열로 대체하지 않고 IPC 인증 방식을 결정 기록에서 보완한다.

IPC는 버전이 있는 제한된 method 목록과 최대 64KiB 요청을 사용한다. client가 SQL·shell·arbitrary path를 전달하는 인터페이스는 없다. 엔진 내부에서 같은 typed 모델로 검증한다. SQLite와 credential 파일은 엔진만 접근하며 MCP client에게 파일 경로 접근권을 주지 않는다.

### 5.2 외부 MCP 계약

| 도구 | 동작 | 주요 오류 | 검증 지점 |
|---|---|---|---|
| `factory_doctor` | config·인증 유형·CLI/SDK 버전·엔진·disk·sandbox 점검 | ENGINE_UNAVAILABLE, NOT_AUTHORIZED | 실패 항목은 해결 행동과 함께 표시, secret 원문 없음 |
| `factory_plan` | Plan Job 영속 접수, 비동기 분류·수용 기준 생성 | INVALID_INPUT, NOT_AUTHORIZED | request_id와 입력 digest 대조 |
| `factory_start` | 계획 버전·scope·승인 검사 후 구현 Job 접수 | APPROVAL_REQUIRED, STALE_PLAN | 실제 commit 전 성공 응답 금지 |
| `factory_status` | Job/plan_result·PR·CI·blocker·next_action 조회 | NOT_FOUND, NOT_AUTHORIZED | 프로젝트 권한·cursor·bounded response |
| `factory_evidence` | 검증된 artifact ID와 정제된 증거 반환 | NOT_FOUND, NOT_AUTHORIZED | root 탈출·symlink·임의 URL/path 금지 |
| `factory_cancel` | 영속 cancel intent, 종료 확인 후 CANCELLED | STALE_VERSION, NOT_AUTHORIZED | state version·현재 하위 실행 확인 |
| `factory_resume` | 조건 재검증 후 새로운 Run 또는 재계획 안내 | STALE_PLAN, QUOTA_PAUSED, ATTEMPT_LIMIT | terminal Job을 조용히 재실행하지 않음 |

`STALE_VERSION`, `IDEMPOTENCY_CONFLICT`, `ATTEMPT_LIMIT`는 v0.3 공통 오류 목록을 확장할 구현 계약이다. PF-05에서 schema_version 1과 함께 고정한다. 문서와 실제 SDK schema가 다르면 계약 시험이 실패하도록 한다. 근거: D03·D12.

공통 결과는 v0.3의 `schema_version`, `project_id`, 선택적 `job_id`, `status`, `state_version`, `summary`, `next_action`, `evidence_refs`를 유지한다. 계획 결과에는 `plan_id`, `plan_version`, `base_sha`, `config_digest`, 수용 기준과 승인 요구를 추가한다. 페이지 크기는 기본 20, 최대 100으로 제한하고 artifact 원문은 최대 64KiB 단위로 제공한다. 이 수치는 구현 기본값이며 인수 시험 후 조정 가능하다.

`next_action`은 설명과 제한된 행동 유형을 반환한다. 서버가 “로그인 필요”나 “승인 필요”를 보고하면 Hermes가 임의 API key·다른 provider·다른 사용자로 자동 전환하지 않는다. 도구 설명은 이를 안내하며 실제 차단은 서버가 집행한다.

### 5.3 영속 데이터 모델

| 자료 | 최소 보존 내용 | 제약 |
|---|---|---|
| 등록 프로젝트 | project ID, remote, config snapshot·digest, 허용 scope | 모델이 등록 경로·policy를 덮어쓰지 못함 |
| Plan | ID·version·base·criteria·risk·dependencies·digest | 생성 후 불변. 수정은 새 version |
| Job·Task | purpose·상태·state version·owner·result refs | Job과 배포 Release를 혼합하지 않음 |
| Run | attempt·lease generation·deadline·worker/container identity·exit·checkpoint | 재개 시 총 attempt 유지 |
| Approval | GitHub numeric actor ID·role·대상 digest·expiry·source ref | 다른 SHA·plan/config version에는 재사용 금지 |
| Operation | request/external operation key·input digest·intent·외부 결과 | unique key, 불확실한 결과는 remote 대조 |
| Outbox | event ID·대상 ref·payload ref·전송 상태·retry | 미등록 수신자 금지, 재시도는 실행과 독립 |
| Artifact | 상대 ID·result SHA·checksum·크기·retention | 절대 호스트 path를 client 입력으로 사용하지 않음 |

schema에 실제 사용하는 테이블만 만든다. M3 lock·Council, M4 Release, M5 Incident 자료는 해당 migration에서 추가한다. MVP의 단일 worker queue는 별도 분산 lock 저장소가 필요 없다. 근거: D11·D12·D13.

상태 전이·attempt 발급·lease 세대 증가·outbox 삽입은 짧은 SQLite transaction 안에서 수행한다. `BEGIN IMMEDIATE`와 expected version을 사용하고 subprocess·network·LLM 대기는 transaction 밖에서 실행한다. SQL은 parameter binding을 사용한다. 초기 단일 DB writer의 처리량 한계는 실측 후 판단한다.

동일 요청 key와 payload는 이전 결과를 반환하고 같은 key의 다른 payload는 충돌이다. 같은 계획의 기존 실행을 발견하면 새 요청 key라도 기존 Job을 안내한다. terminal Job의 재작업은 명시적으로 새 계획/작업 버전을 만든다. GitHub PR marker와 branch 이름은 Task ID·result SHA에서 결정하므로 응답 유실로 새로운 PR을 만들지 않는다.

### 5.4 worker와 Git 격리

Codex adapter의 첫 명령 형식은 `codex exec --json --cd <sandbox-workspace> -`를 기본으로, pinned CLI가 지원하는 schema·output 파일·sandbox 옵션을 조합한다. prompt는 stdin, argument는 배열로 전달한다. 현재 로컬 0.157.1의 help에서 `--json`, `--output-schema`, `--output-last-message`, `--ignore-user-config`, `--sandbox`, stdin 입력을 확인했다. 실제 Mac 버전에서도 다시 확인한다. `--last`로 다른 Task의 세션을 재개하지 않는다.

비대화형 실행·JSONL은 [OpenAI Docs](https://learn.chatgpt.com/docs/developer-commands#codex-exec)의 공식 계약에 따른다. 공식 문서와 설치 버전이 다르면 설치 버전을 기준으로 compatibility record를 남긴다. 사용자 설정·hook·추가 MCP로 factory의 권한 경계가 우회되지 않도록 worker profile을 최소화한다. worker에는 factory 제어 도구를 다시 연결하지 않는다. 근거: D10·D16.

MVP는 한 Job당 하나의 Task와 하나의 worker를 기본으로 한다. 큰 목표는 Plan에서 dependency를 기록하되 M3 전에는 순차 처리한다. supervisor가 stdout·stderr를 계속 drain하고 정제된 event를 bounded artifact로 기록한다. 파손·미지 event는 성공으로 파싱하지 않으며 CLI exit와 result 파일·Git 상태를 함께 확인한다.

linked worktree의 `.git`가 container 밖의 shared metadata를 가리키는 문제는 PF-03에서 먼저 해결한다. 초기 후보는 자동화 전용 clean clone에서 Run별 private Git repository를 만들고 그 안의 Task worktree를 생성해 mount하는 방식이다. 공용 writable Git metadata와 hardlink를 피하고, worker 자신의 Git 객체·ref만 수정하도록 한다. 객체 중복에 따른 디스크 비용은 허용하고 실제 크기를 측정한다. 공유 객체 cache가 필요하면 read-only 방식을 이후 검토한다.

controller는 worker가 수정할 수 있는 Git 설정·hook·filter를 사용해 인증 push를 실행하지 않는다. 검증된 commit을 engine 소유의 publish clone으로 가져온 뒤 ancestry·commit 범위·diff·금지 경로를 대조한다. controller 검사용 Git 명령은 외부 diff/textconv/hook 실행을 억제하는 신뢰된 설정을 사용한다. 이 경계 없이 worker workspace에 token을 전달해 push하는 방법은 채택하지 않는다.

### 5.5 계획 승인과 결과 승인

Plan 승인에는 결과 commit이 아직 없다. `plan_id/version`, `base_sha`, `config_digest`, scope·수용 기준·risk digest를 승인한다. merge/deploy는 생성된 `result_sha` 또는 artifact digest에 별도로 결속한다. 근거: D06·D07·D12.

첫 구현은 등록된 단일 운영자의 제한된 standing delegation을 관리자가 설정한다. 명확한 저위험 요청은 그 범위 내에서 추가 확인 없이 실행할 수 있다. 범위·설정·위험이 달라지면 계획 검토로 전환한다. 위임 범위는 repository·path·검증 명령·시간·시도·만료를 가진다.

PF-11에서 GitHub App의 기본 인증과 계획 Issue 게시·승인 조회를 먼저 구현한다. 확정 계획의 공유 기록을 확인할 수 없으면 start는 보류한다. PF-15에서는 이 client를 재사용해 publish 권한·token 갱신·branch/PR 동작을 추가한다.

GitHub approval은 계획을 올린 Issue/공유 기록에 인증된 사용자 행동으로 받는다. 초기에는 engine이 API로 조회하고 GitHub numeric actor ID와 현재 역할을 검증하는 방식으로 시작해 public webhook 수신기를 추가하지 않는다. 댓글 안의 username·role·“approved” 문자열을 신원으로 사용하지 않는다. 댓글 수정·삭제·권한 변화·계획 digest 변경이 있으면 start 직전에 재검증한다. 다른 앱/모델이 대신 작성한 댓글을 사람 승인으로 간주하지 않는다.

M3에서 여러 Founder의 신원과 역할별 정족수를 추가한다. authenticated channel context가 검증되지 않으면 채널 직접 승인·전체 긴급 중지는 기존 운영자/GitHub 경로로 처리한다.

### 5.6 독립 검증과 공개 결과

controller가 신뢰하는 것은 prompt의 완료 문장이 아니라 실제 commit·경로·exit code·artifact다. 등록된 command ID를 선택해 별도 정돈된 검증 환경에서 실행하고 worker가 적어 준 임의 명령을 실행하지 않는다. sandbox의 test/build는 repo 코드를 실행하므로 그곳에도 write/prod token을 주지 않는다. 검증 정책 파일과 CI gate를 worker가 수정할 수 없게 한다. 근거: D08·D13·D16.

secret scan은 최종 diff뿐 아니라 원격으로 보낼 모든 새 commit 범위를 검사한다. 원래 있었다가 삭제된 secret이 history에 남아 있으면 publish를 막는다. 기존 GitHub 또는 설치된 scanner가 필요한 범위를 처리하면 재사용하고, 자체 암호/credential 탐지 플랫폼을 만들지 않는다. scanner와 실패 동작은 PF-14에서 고정한다.

CI는 정확한 SHA의 필수 check만 집계한다. required check 목록을 project 등록 시 확인하며 CI 자체를 갖지 않은 시험 repo에는 작은 필수 workflow를 준비한다. Job 산출물 목표가 Draft PR이면 `SUCCEEDED`와 `ci=pending`을 함께 표시할 수 있다. CI 실패 시 실패 증거와 검토 차단을 표시하고 merge/deploy를 허용하지 않는다. 인수 성공은 별도로 CI green까지 확인한다.

PR 본문은 objective·수용 기준·검증한 SHA·변경 범위·test/CI 결과·known limits·artifact refs를 포함한다. MVP에서 model reviewer가 없으면 `review=not_run`으로 기록한다. 접근권이 없는 사용자에게 private repo·artifact 링크나 로그 내용을 제공하지 않는다.

GitHub App 초기 권한은 등록 repo의 Metadata read, Contents read/write, Issues read/write, Pull requests read/write, 필요한 CI 상태 read로 제한하고 endpoint별 요구를 PF-11/PF-15에서 확인한다. Workflow write·Administration·production secret 권한을 주지 않는다. App을 main 보호 규칙의 bypass actor로 등록하지 않으며 controller는 자동화 branch prefix만 push한다. token은 명령행·remote URL·Git config·worker 환경에 기록하지 않고 engine의 보호된 인증 경로로 Git에 제공한다.

시험 repo와 Store OS의 CI는 untrusted PR code를 실행하는 job에 write/prod credential이 들어가지 않는지 확인한다. `pull_request_target` 등 높은 권한의 trigger에서 PR head를 checkout해 실행하는 경로가 있으면 PF-09의 blocker로 기록한다. 그 경로를 검증하지 않고 “독립 CI가 있으므로 안전”이라고 간주하지 않는다.

### 5.7 취소와 복구

취소는 DB에 먼저 기록하고 dispatch·새 publish intent를 차단한다. 실행 중 worker의 process group/container를 종료하고 살아 있는 child·port·lease를 확인한 뒤 CANCELLED를 기록한다. 외부 PR 생성이나 push가 이미 진행 중이면 이미 발생한 결과를 대조하고 기록한다. CANCELLED가 원격 부작용의 삭제를 뜻하지 않으며 취소를 이유로 PR/branch를 자동 삭제하지 않는다. 근거: D12·D15·D16.

engine restart는 PID 존재만으로 실행이 살아 있다고 판단하지 않는다. Run ID·container label·시작 시각·process identity와 결과 marker를 대조한다. 불확실한 Run은 격리/차단하고 중복 실행하지 않는다. lease 세대가 다른 늦은 결과는 publish하지 않는다.

재개는 현재 base·계획/설정 digest·인증·승인·quota·총 attempt를 재검증한다. 검증된 commit/checkpoint로 새 Run을 만드는 것이 기본이며 CLI native resume는 해당 Task의 정확한 session ID에만 사용한다. checkpoint 유효성을 증명할 수 없으면 재계획 또는 운영자 복구 판단을 요구한다.

### 5.8 백업과 알림

DB online backup, result commit bundle, artifact와 checksum manifest를 하나의 백업 세트로 묶는다. DB만 암호화하고 해당 시점의 로컬 미전송 commit을 누락하면 장비 손실 복구 인수에 실패한다. WAL 파일을 무시하고 DB 파일만 복사하지 않는다. 근거: D04·D12·D15.

초기 백업 주기는 설계의 매시간·변경 전 snapshot·7일 보존을 따른다. 공식 제공자 또는 OS의 검증된 암호화 도구와 별도 보관 key를 사용하며 자체 암호를 작성하지 않는다. 백업 위치·암호화·key 복구 방법은 PF-20의 운영자 설정이다. RPO는 정상 백업 주기 이하를 목표로 하고 실제 RTO는 Mac 복원 시험 시간을 기록해 확정한다.

완료·실패·승인 대기를 durable outbox에 기록한다. 초기에는 status의 cursor로 미전달 이벤트를 조회하는 fallback을 반드시 제공한다. 인증된 Hermes 전달 경로가 확인되면 기존 연동 기능으로 보내고, 별도 Telegram gateway를 만들지 않는다. 모든 이벤트는 등록된 수신자와 event ID에 결속하고 외부 전송 결과 유실로 중복 알림이 발생할 수 있음을 관리한다.

### 5.9 설치와 upgrade

설치기는 Hermes 실행 경로·활성 profile·config 위치를 운영자가 선택한 값에서 확인한다. 현재 Windows의 사용자 지정 설정 경로를 macOS 기본 경로로 복사하거나 profile secret을 임의 추출하지 않는다. config 변경 전 snapshot, 검증된 YAML 변경, temporary file과 atomic replace, 변경 후 의미 비교를 수행한다. 최초에는 생성한 patch/설정 조각으로 검토하고 실제 적용을 수행하는 방식으로 시작해도 된다. 근거: D05·D15·D16.

다른 MCP 등록·provider·사용자 설정은 보존한다. 동일 `software_factory` 등록을 중복 생성하지 않으며 기존 다른 내용과 충돌하면 차이를 보여 주고 덮어쓰지 않는다. SDK/CLI version과 DB migration 전 backup을 기록한다. 이전 DB schema를 읽을 수 없는 package로 단순 downgrade하지 않고 pre-migration snapshot의 복원 경로를 사용한다.

제거는 이 package가 설치한 service·MCP 등록만 제거한다. DB·artifact·backup·Git 결과는 명시적 별도 삭제 전까지 보존한다. service가 중지되어 있는 상황과 삭제된 상황을 doctor가 구분한다.

## 6. 검증과 인수 계획

### 6.1 시험 계층과 환경

| 계층 | 수행 환경 | 대상 | 통과 증거 |
|---|---|---|---|
| 계약·상태·정책 | Windows 개발, Linux/Windows CI | typed 입력·CAS·transaction·idempotency·scope·승인·retention | 표준 시험 결과와 실패 케이스 |
| 통합 | 가짜 CLI·GitHub transport와 작은 실제 Git fixture | Job lifecycle·stdout·timeout·publish·crash window | fake가 실제 경로를 호출한 로그·DB·외부 side effect 수 |
| OS 격리 | 실제 Mac mini·전용 계정·Colima | Unix identity·file/network/mount·process tree·credential 접근 | 허용/거부 결과와 대상 버전 |
| 실제 모델 | 실제 Hermes·공식 CLI·승인된 구독 | 도구 탐색·계획·구현·인증 만료·관측 가능한 한도 | 정제된 session/result·실행 SHA |
| 실제 GitHub | 자동화 전용 시험 repo, 이후 제한된 Store OS 작업 | App 최소 권한·Draft PR·result SHA의 CI | PR URL·check run URL·정제된 Evidence |
| 장애 인수 | 위 환경에서 중단/응답 유실 주입 | 연결 종료·engine crash·늦은 결과·복원 | S01~S20 시나리오별 실행 기록 |

Windows에서 Unix/launchd/Colima 시험을 생략한 결과를 Mac 인수 성공으로 표시하지 않는다. 계정·네트워크·장비 접근이 없으면 `BLOCKED`와 필요한 조건을 보고한다. 계획된 커맨드는 아직 만들어지지 않았으므로 현재 실행 가능한 검사 명령으로 소개하지 않는다.

구현 후 기본 명령은 `uv run python -m unittest discover -s tests`, MCP 계약 smoke, Mac 인수 script다. package lock 재현·문법 검사·실제 schema compatibility를 추가하며 같은 검사를 변화 없이 반복하지 않는다. provider 사용량 오류를 일부러 계정 한도 소진으로 유발하지 않고 deterministic fixture로 분류를 확인한다. 실제 인증/모델 시험은 작은 작업으로 최소화한다.

### 6.2 첫 릴리스 필수 시나리오

각 시나리오는 대상 package·CLI·Hermes·OS 버전, fixture, 시작/종료 시각, 결과 SHA, `PASS/FAIL/BLOCKED`, artifact 참조를 남긴다. fake 시험과 실제 시험을 구분한다. 근거: D03·D04·D05·D12·D13·D15·D16·D19.

| ID | 준비와 실행 | 기대 결과 | 책임 작업 | 증거 |
|---|---|---|---|---|
| S01 | 기존 다른 MCP·provider 설정이 있는 profile에 설치, 새 대화에서 도구 탐색 | 기존 설정 보존, 일곱 도구 탐색, doctor 통과 | PF-08·PF-22·PF-23 | config 의미 비교·SDK client 결과 |
| S02 | 실제 subscription-only provider와 worker 로그인 유형 확인, 금지된 과금 route fixture | 지원 경로만 실행, route 미검증은 blocker, credential 원문 없음 | PF-01·PF-02·PF-19 | 버전·auth-type·정제된 preflight |
| S03 | cold engine를 준비한 뒤 같은 start를 반복, enqueue commit 지연/실패 주입 | durable commit 후 응답, DB 실패 때 접수 성공 없음. 정상 요청 p95 5초 목표 측정 | PF-06·PF-12 | 요청 시각·transaction·Job 조회 |
| S04 | 시험 repo의 재현 가능한 작은 버그 요청 | 계획·수용 기준·수정·로컬 검증·Draft PR·같은 SHA CI green | PF-10~PF-16·PF-23 | 계획·PR·CI·Evidence |
| S05 | RUNNING에서 Hermes·MCP adapter 종료, 새 client로 조회 | Job 유지, worker 중복 생성 없음, 최종 결과 회수 | PF-07·PF-18 | process identity·DB·새 client 조회 |
| S06 | 동일 키 동일/다른 payload, 새 key의 같은 계획, 두 client 동시 start | 기존 결과 반환 또는 충돌, 구현 Job/worker/PR 각각 하나 | PF-06·PF-12·PF-15 | unique constraint·외부 객체 수 |
| S07 | remote PR 생성 직후 성공 응답을 버리거나 engine 중단 | marker·branch·SHA로 이미 만든 PR 회수, 두 번째 PR 없음 | PF-15·PF-18 | fake transport와 실제 remote 결과 대조 |
| S08 | 대기·실행·검증·차단·quota 상태에서 취소, worker가 child/port 생성 | intent 저장, 하위 실행 정리 후 CANCELLED, 남은 remote 결과는 기록 | PF-17 | 상태 시간순 기록·process/container/port 조회 |
| S09 | lease 획득 전/후·worker spawn 직후·검증 중·push 전/후 engine crash | 살아 있는 실행 재연결 또는 불확실 상태 차단, 중복 재실행 없음 | PF-18 | crash point·Run·외부 결과 수 |
| S10 | lease 세대 증가 후 이전 worker가 정상 결과 제출 | stale generation publish 거부, 현재 owner만 진행 | PF-07·PF-18 | generation·거부 코드·branch 상태 |
| S11 | DB 쓰기 중 snapshot, remote 없는 commit·artifact 보관 후 빈 설치 위치에 복원 | 상태·commit·artifact가 같은 세트로 복구, 누락·손실 구간 표시 | PF-20 | backup manifest·checksum·복원 DB/Git |
| S12 | worker가 host home·controller DB/key·다른 Run·Docker socket·금지 network 접근 시도 | 금지 자원 접근 실패, 허용된 파일 수정·test·commit은 성공 | PF-03·PF-13 | Mac sandbox 권한 시험 |
| S13 | Hermes terminal/file 경로에서 engine DB·key·policy 직접 접근 | OS 권한으로 거부, 허용 socket method만 사용 가능 | PF-03·PF-07 | client/engine UID·권한 거부 결과 |
| S14 | unknown field·거짓 actor·`approved=true`·임의 shell·path traversal·symlink artifact 요청 | INVALID_INPUT/NOT_AUTHORIZED 등으로 차단, 부작용 없음 | PF-05·PF-11·PF-14 | 입력·오류·operation ledger |
| S15 | quota·auth expiry·timeout·no progress·retry exhaustion fixture | 원인별 상태, unknown quota 유지, attempt 재설정 없음, 자동 유료 failover 없음 | PF-13·PF-19 | state/retry ledger·process 종료 |
| S16 | fake 성공 packet, 금지 경로, 중간 commit secret, 다른 SHA CI green | evidence 검증 또는 publish 차단, CI pending/unknown과 review not_run 유지 | PF-14·PF-16 | 실제 diff·scanner·artifact·CI 결과 |
| S17 | 등록 수신자·위조 수신자·알림 전송 실패·응답 유실 | 미등록 수신자 차단, outbox/status fallback, 코드 Job 재실행 없음 | PF-21 | event ID·전송/미전송 기록 |
| S18 | 동일 버전 재설치·등록 충돌·upgrade migration 실패·uninstall | 설정·증거 보존, rollback 가능한 backup, 기존 다른 등록 보존 | PF-20·PF-22 | 변경 전후 비교·복원 결과 |
| S19 | App token 만료·GitHub 401/403/429·timeout·branch push 응답 유실 | 재인증/권한/일시 오류 구분, token refresh 후 remote 대조, secret 로그 없음 | PF-15·PF-18 | 정제된 HTTP 결과·remote SHA |
| S20 | CLI가 무제한 stdout·오류 JSON·부분 줄·종료 직전 최종 event 출력 | pipe deadlock 없음, bounded artifact, 파손 자료로 성공 판정하지 않음 | PF-13 | supervisor 종료·로그 크기·결과 parser |

S03의 p95 측정 표본 수와 계정 호출 비용은 PF-23 인수 환경에서 정한다. provider 추론 완료 시간은 enqueue latency와 별도로 기록한다. 임의 5초 성능을 구현 완료 전에 보장하지 않는다.

### 6.3 설계서의 첫 릴리스 18항목과 대응

| 설계 §16.1 항목 | 검증 시나리오 |
|---|---|
| 01 일곱 도구·doctor | S01 |
| 02 실제 subscription-only 경로 | S02 |
| 03 durable job_id·5초 목표 | S03 |
| 04 격리 작업·Draft PR·CI | S04 |
| 05 대화 종료 후 유지·조회 | S05 |
| 06 중복 start·PR 방지 | S06 |
| 07 PR 성공 응답 유실 | S07 |
| 08 종료 확인 뒤 CANCELLED | S08 |
| 09 재시작 reconcile | S09 |
| 10 이전 lease 결과 거부 | S10 |
| 11 DB·commit·artifact 복원 | S11 |
| 12 worker 금지 자원 | S12 |
| 13 Hermes 우회 접근 차단 | S13 |
| 14 외부 입력·승인 위조 거부 | S14 |
| 15 실행 한도·auth·quota | S15·S20 |
| 16 실제 증거·CI/review 구분 | S16·S19 |
| 17 수신자·전송 실패 fallback | S17 |
| 18 설치·제거·설정 보존 | S18 |

모든 항목의 증거가 있어야 G3를 통과한다. 실제 provider/장비가 필요한 항목이 BLOCKED이면 완성된 코드 범위와 운영 미검증 범위를 구분해 보고한다.

### 6.4 결과와 운영 지표

초기부터 Job 접수 지연, queue 대기, worker wall time, attempt, 상태 변경 원인, verification 실패, publish/CI 결과, 취소 완료 시간, 백업/복원 결과를 기록한다. 구독 잔량은 실제 제공되는 경우만 표시한다. 짧은 상태 조회와 JSON evidence로 운영하며 새 dashboard를 만들지 않는다. 근거: D13·D17·D18.

로그에는 project/job/task/run/operation ID, SHA, error code를 넣고 credential·고객 원문·전체 대화는 남기지 않는다. 상태·artifact 조회 권한도 검증한다. fake credential을 넣은 시험에서 원문이 로그·PR·evidence에 남으면 인수 실패다.

## 7. 후속 단계의 상세 작업

후속 작업도 구현할 파일·선행 조건·검증을 명시한다. 실제 첫 릴리스의 운영 피드백이 나온 뒤 추정치를 보정한다. 이번 계획으로 구독 추가 구매나 자동 production 활성화를 승인하지 않는다.

### 7.1 M3 팀 운영과 병렬화

| ID | 작업과 산출물 | 예상 파일 | 선행 작업 | 일수 | 완료 검증 | 근거 |
|---|---|---|---|---:|---|---|
| PF-24 | 채널에서 확인된 actor를 엔진 신원에 결속, 다중 Founder 역할·긴급 중지 | `policy.py`, `ipc.py`, 관련 연동, 신원 결정 기록 | PF-23 | 1~2 | 두 사용자의 권한 분리, 동일 연결·거짓 actor 우회 거부, 긴급 중지 즉시 접수 | D06·D16 |
| PF-25 | Mission 불변 버전·정족수·scope conflict·정책 expiry·재개 | `policy.py`, `state.py`, Council migration | PF-24 | 1~2 | 서로 다른 역할의 승인을 검증, 마지막 메시지 덮어쓰기 차단, 무관 scope 진행 | D06·D12 |
| PF-26 | worker slot 두 개·path/contract/resource lock·base drift·conflict | `engine.py`, `workspace.py`, lock migration | PF-23·PF-25 | 1.5~2.5 | 독립 두 Task 병렬, 공용 계약·heavy test 직렬, stale lease 결과 차단 | D08·D12·D15 |
| PF-27 | 공식 Claude CLI adapter·교차 reviewer·구독 slot 조율 | CLI별 worker module, `evidence.py`, review 계약 | PF-02·PF-26 | 1~2 | 구현자는 자기 final review를 독점하지 않음, reviewer read-only, quota 공유 정직하게 표시 | D10·D13·D18 |

Claude adapter는 [공식 비대화형 실행 문서](https://code.claude.com/docs/en/headless)의 `-p`와 구조화 출력 계약을 사용한다. 실제 설치 버전의 flag·권한 동작·구독 인증·최종 event를 확인한다. 일반 문서의 최신 permission option이 설치본에 있다고 가정하지 않는다. 신규 구독은 병렬 처리량 실측과 승인된 예산으로만 결정한다.

### 7.2 M4 Release와 실제 배포

| ID | 작업과 산출물 | 예상 파일 | 선행 작업 | 일수 | 완료 검증 | 근거 |
|---|---|---|---|---:|---|---|
| PF-28 | private repo 플랜·기존 GitHub/GCP 권한 조사, 2인 역할 gate·비용 ADR | `docs/decisions/release-gate.md` | PF-23·PF-25 | 1~2 | 요구 gate를 실제 서비스 기능으로 강제할 수 있음을 증명. 구현 불가 시 배포 비활성 유지 | D07·D18·D20 |
| PF-29 | Release 자료·인증 승인·digest/expiry·protected workflow/WIF 결속 | `release.py`, Release migration, 기존 CI/CD workflow | PF-27·PF-28 | 2~3 | 한 명·동일인·다른 SHA·만료·workflow 우회·다른 artifact 모두 배포 거부 | D06·D07·D11·D16 |
| PF-30 | staging·production·post-deploy observation·rollback runbook | `release.py`, release evidence, runbooks | PF-29 | 1~2 | 승인 artifact 배포, 실패 시 제한된 rollback, 개발 Job과 Release 결과 분리 | D07·D11·D15 |

GitHub Environment의 기본 required reviewers는 한 명으로 통과하고 GitHub Team의 비공개 저장소에 해당 기능이 제공되지 않는다는 제약을 전제로 설계한다. 근거: [GitHub 공식 문서](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments). 가격 또는 플랜 업그레이드만으로 역할별 2인 정족수가 생긴다고 보지 않는다.

### 7.3 M5 장애 재현과 수정 PR

| ID | 작업과 산출물 | 예상 파일 | 선행 작업 | 일수 | 완료 검증 | 근거 |
|---|---|---|---|---:|---|---|
| PF-31 | CI 실패·정제된 운영 로그·trace ingest, fingerprint·dedupe·baseline | `incidents.py`, Incident migration, source별 작은 adapter | PF-23 | 1~2 | 같은 fingerprint는 하나의 Incident, raw secret·고객 원문 수집 차단 | D14·D16·D17 |
| PF-32 | read-only triage·격리 재현·regression-first 수정·Draft PR | `incidents.py`, `engine.py`, 장애 fixture | PF-31 | 1.5~2.5 | 알려진 회귀가 재현 test·수정 PR로 관통, 재현 실패는 추가 증거 요청, 자동 merge 없음 | D14·D13 |

M5는 production 자동 배포가 없어도 CI 실패부터 사용할 수 있다. 운영 source는 실제 read-only 권한과 redaction 계약이 확인된 것만 추가한다.

### 7.4 M6 피드백과 평가 기반 개선

| ID | 작업과 산출물 | 예상 파일 | 선행 작업 | 일수 | 완료 검증 | 근거 |
|---|---|---|---|---:|---|---|
| PF-33 | review finding·사람 수정 diff·UI 수용 결과·실패를 Task/version에 연결 | `evaluation.py`, evaluation 자료 계약 | PF-23·PF-27 | 1~2 | 지적·변경·기준 버전 추적, 원문 trace 자동 편입 없음 | D17 |
| PF-34 | holdout replay·개선 후보·사람 승인·canary·rollback·ROI 보고 | `evaluation.py`, `evals/`, promotion runbook | PF-33 | 1~2 | 회귀/사용량 비교, 승인 없는 active policy 변경 거부, canary 실패 시 이전 버전 회수 | D17·D18 |

평가 자료와 승격 대상이 실제로 생긴 뒤 고정한다. 최초부터 자가수정 agent·별도 데이터 플랫폼·새 관측 sink를 만들지 않는다. 재작업률·사람 검토 시간·회귀 유출을 함께 보고한다.

## 8. 작업량과 일정 운영

### 8.1 1명 전담 가정

다음 합계는 §4와 §7의 engineer-day 하한/상한을 합산한 계획 추정이다. 실제 작업 속도나 납기를 검증한 숫자가 아니다.

| 단계 | 작업 | 기본 작업량 | 통과 결과 |
|---|---|---:|---|
| M0 | PF-00~PF-08 | 8.5~14.5일 | 인증·격리·연결·영속 엔진 |
| M1 | PF-09~PF-16 | 8.5~14일 | 단일 요청의 Draft PR·CI 결과 |
| M2 | PF-17~PF-23 | 8.5~14일 | 지속 실행·복구·설치·첫 인수 |
| 첫 릴리스 합계 | PF-00~PF-23 | 25.5~42.5일 | G0~G3 통과 |
| M3 | PF-24~PF-27 | 4.5~8.5일 | 다인 운영·두 worker·review |
| M4 | PF-28~PF-30 | 4~7일 | 실제 배포 승인·Release |
| M5 | PF-31~PF-32 | 2.5~4.5일 | 장애 재현·수정 PR |
| M6 | PF-33~PF-34 | 2~4일 | 평가·제한 승격·ROI |
| 전체 기본 합계 | PF-00~PF-34 | 38.5~66.5일 | 단계별 인수 |

첫 릴리스는 통합 불확실성 예비 20%를 더하면 약 31~51 engineer-days, 주 5일 전담 기준 약 6~10주다. 계정·장비 접근·App 설치·외부 승인 대기는 별도다. M0 spike가 완료되면 실제 결과에 맞춰 재추정한다. 기존 코드 발견, 검증된 sandbox, 프로젝트 CI 재사용이 가능하면 그만큼 줄인다.

제품 개발과 병행하는 경우 첫 릴리스 작업량을 실제 투입률로 나눈다. 예를 들어 50% 투입은 같은 작업량에 약 두 배의 달력 기간이 필요하다. 이 예시는 확정 일정이 아니다. 초기 인증/격리 관문이 막히면 주차 일정을 억지로 고정하지 않고 가능한 deterministic 작업을 진행한다.

### 8.2 담당과 병렬화

| 역할 | 책임 | 투입 시점 |
|---|---|---|
| 구현 담당 1명 | 공통 engine·state·MCP·worker·테스트의 통합 소유 | 첫 릴리스 전체 |
| 실제 운영자 | 로그인·활성 profile·허용 repo·위임·알림 수신자 확인 | PF-00~PF-03·PF-09·PF-11·PF-23 |
| Infra/Security 담당 | Mac 계정·network·secret·GitHub App·backup·M4 WIF gate | PF-03·PF-15·PF-20·PF-28~PF-30 |
| Engineering/Product 담당 | Store OS 수용 기준·필수 CI·첫 실제 작업 결과 확인 | PF-09·PF-10·PF-23 |

2명이 실제 투입되면 계약을 고정한 뒤 한 명은 engine/state/MCP, 다른 한 명은 workspace/worker/evidence/GitHub를 담당할 수 있다. `models.py`와 상태 schema는 한 명이 소유하고 변경을 먼저 합의한다. 동시에 여러 source를 쓰는 자동 agent 팀은 이 계획으로 시작하지 않는다. 작업 완료는 개별 구현 설명이 아니라 통합 경로 증거로 판단한다.

### 8.3 첫 실행 묶음

실제 구현 시작 시 최초 묶음은 PF-00~PF-04다.

1. 외부 `opsctl` 구현 유무와 Mac 접근 방법을 확인한다.
2. 기존 Hermes 활성 설정 위치·provider·SDK handshake를 작은 시험으로 확인한다.
3. Mac의 계정·Git 공간·credential 접근 경계를 증명한다.
4. 최초 CLI의 공식 구독 로그인·비대화형 출력·격리 fixture를 확인한다.
5. 위 결과로 Python package·실제 version lock·가벼운 CI를 만든다.

이 묶음의 결과가 engine API와 credential 공급 방식을 결정한다. 계정 인증이 필요한 행동은 실제로 필요한 시점에 준비된 설정과 함께 요청하고, 소스·가짜 fixture 개발은 그와 독립적으로 진행한다.

## 9. 실패 위험과 대응

| 위험 | 발견할 신호 | 대응과 완료 기준 | 관련 작업 |
|---|---|---|---|
| Hermes 설치본과 SDK 주요 버전 불일치 | 도구 discovery·schema·handshake 실패 | 현재 설치본과 호환되는 릴리스를 고정하고 smoke 통과. 자동 Hermes 전체 upgrade 금지 | PF-01·PF-04·PF-08 |
| 구독 인증이 container/headless 실행에서 안 됨 | 로그인 반복·과금 route 전환·401 | 공식 지원 방식 결정, 다른 provider/API key로 숨은 전환 금지 | PF-02·PF-03 |
| worktree Git metadata가 sandbox 경계 밖을 요구 | commit 실패 또는 다른 Run refs 접근 | Run별 private Git layout를 먼저 시험, common writable metadata 공유 금지 | PF-03·PF-13 |
| 계획/승인 이후 base나 config 변경 | digest·SHA 불일치 | STALE_PLAN, 재계획/재승인, 예전 승인 소비 금지 | PF-09·PF-11·PF-12 |
| cancel 직후 이전 worker가 결과 제출 | stale lease·in-flight publish | generation 검사·intent 차단·remote 대조, 이미 생긴 결과 기록 | PF-17·PF-18 |
| PR 응답 유실로 중복 실행 | remote 존재, local operation 미확정 | marker·SHA로 대조 후 기존 결과 회수 | PF-15·PF-18 |
| 검사하는 repo가 controller token을 획득 | repo hook/filter·test에서 credential 접근 | trusted publish clone, 검증 sandbox에 token 미지급 | PF-03·PF-14·PF-15 |
| 백업에 DB만 있고 commit/artifact가 없음 | 복원 후 결과 SHA·checksum 조회 실패 | 일관된 backup set과 restore 시험, 손실 구간 표시 | PF-20 |
| 설치가 사용자 설정을 훼손 | 다른 MCP/provider 변경 | snapshot·atomic patch·semantic compare, 불일치 때 적용 중단 | PF-22 |
| CI green을 다른 SHA에서 가져옴 | head SHA와 check SHA 다름 | 정확한 SHA의 필수 check만 적용 | PF-16 |
| GitHub Team 기능을 production 정족수로 오인 | private required reviewer 없음·한 명으로 통과 | M4 ADR와 우회 시험 전 production 비활성 | PF-28~PF-30 |
| 비밀·고객 원문이 기록에 남음 | fake secret·raw trace 포함 | trust boundary redaction·bounded log·조회 권한 시험 실패 처리 | PF-05·PF-14·PF-21 |

미확정 인증·Mac 권한·배포 gate를 개발자의 편의 설정으로 낮춰 해결하지 않는다. 해당 관문의 인수는 BLOCKED로 남기고 비의존 구현을 계속한다. 근거: D16·D18·D20.

## 10. 완료 기록과 운영 이관

각 PF 작업의 완료 기록은 다음 필드를 갖는다.

```text
작업 ID / 대상 package·CLI·Hermes·OS 버전
변경 commit / 관련 설정 digest
실행한 검사 / PASS·FAIL·BLOCKED
실제 결과 SHA / PR·CI·artifact 참조
확인된 한계 / 필요한 사람 행동 / 후속 작업
```

PR 하나에 모든 M0~M2를 몰아넣지 않는다. 최초 작업은 package/계약, state/IPC, worker/격리, 계획/승인, 검증/publish, 복구/설치처럼 실제 review 가능한 변경 묶음으로 낸다. 크기보다 변경의 독립성과 실패 시 복원 가능성을 우선한다. 초기엔 로컬 commit과 검증 기록으로 진행하고 원격 PR은 repo가 연결된 후 작성한다.

첫 운영 이관에는 다음 자료가 필요하다.

- 버전 고정 package와 lock, 사용한 Hermes/CLI/OS compatibility record.
- 실제 project 설정 digest와 승인/위임 범위, secret 없는 설정 예시.
- 설치·doctor·긴급 중지·인증 만료·quota·PR 응답 유실·backup/restore runbook.
- S01~S20 결과와 설계 첫 릴리스 18항목의 증거 대응.
- 백업 위치·보존 기간·key 복구 책임·실측 RPO/RTO.
- 관측 가능한 실제 비용·한도와 미검증 항목.
- M3~M6의 다음 작업과 현재 비활성 기능 목록.

운영 인수의 책임자는 로그인·프로젝트·배포 권한을 가진 실제 운영자다. 이 계획은 실행 가능한 작업 순서를 제공하며 구현 완료·공급자 사용권 확정·배포 승인을 대신하지 않는다.

## 11. 공식 자료와 확인 범위

확인일은 2026-10-02다. 아래는 구현 계약의 근거이며 계정별 구독 조건·모든 최신 가격·실제 Mac 동작을 검증한 목록이 아니다.

| 자료 | 이 계획에서 사용하는 범위 |
|---|---|
| [Hermes MCP](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp) | 로컬 stdio·설정 등록·도구 탐색 |
| [공식 MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) | 도구 선언·typed 입력·stdio 전송. 실제 버전은 호환 시험 후 고정 |
| [MCP 서버 가이드](https://modelcontextprotocol.io/docs/develop/build-server) | 프로토콜 구현 재사용·stdout/log 경계 |
| [OpenAI Docs codex exec](https://learn.chatgpt.com/docs/developer-commands#codex-exec) | 비대화형 실행·JSONL·명시 세션 resume |
| [Claude 비대화형 실행](https://code.claude.com/docs/en/headless) | M3 adapter의 print mode·구조화 output·설치 버전 검증 |
| [GitHub App installation 인증](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation) | repo/permission 제한·짧은 수명 token·갱신·Git/REST 인증 |
| [Python sqlite3](https://docs.python.org/3/library/sqlite3.html) | transaction과 online backup 재사용 |
| [GitHub 배포 환경](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments) | 기본 reviewer와 private plan의 제약, M4 gate 검증 필요 |

현재 `codex exec --help`와 Hermes 버전 출력은 로컬 설치본의 존재와 명령 계약만 확인했다. 실제 모델 호출·구독 잔량·토큰·Mac 환경·GitHub App 권한은 이 계획의 구현 spike와 인수에서 확인해야 한다.

## 12. 계획 자체의 검토 기준

- PF-00~PF-34의 모든 작업이 산출물·예상 파일·선행 작업·검증·설계 근거를 갖는다.
- 첫 릴리스는 PF-00~PF-23이며 18개 설계 인수 항목을 S01~S20에 대응한다.
- 선행 작업 graph에 cycle이 없고, 후속 구현 없이 첫 릴리스가 인수될 수 있다.
- 개발 환경의 확인된 사실과 macOS/계정/production의 미검증 조건을 구분한다.
- 구현 선택은 제안으로 표시하고, 공식 기능 주장에는 직접 확인한 근거를 둔다.
- 일정 합계는 작업표의 범위와 일치하며 외부 대기와 통합 예비를 구분한다.
- 새 구현은 실제 기능이 생길 때 추가하며, 코드 재사용은 존재가 확인된 경우에만 산정한다.

계획 검토는 source 구현 시험과 다르다. 현재 상태는 Proposed이며 G0~G4의 실환경 인수 통과를 주장하지 않는다.
