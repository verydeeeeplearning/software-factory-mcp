# 저장소 정리 보고서 20261003-232745

상태: 저위험 정리 실행 완료, 삭제 후보 7개는 사용자 요청으로 삭제 완료(7절 참조)
실행 ID: 20261003-232745
작업 일시: 2026-10-03 23:27 (Asia/Seoul)
관련 기록: [MANIFEST.csv](MANIFEST.csv), [RESTORE.md](RESTORE.md)
검토 보관소: `_DELETE_REVIEW/20261003-232745/`

## 1. 저장소 진단

### 1.1 저장소 유형과 구성

이 저장소는 Python 애플리케이션이다. 패키지 이름은 `software-factory-mcp`이고, 소스는 `src/opsctl/` 1개 패키지로 구성된다. 또한 빌드 백엔드는 hatchling이고, 패키지 매니저는 uv(`uv.lock`)다. Python 요구 버전은 `>=3.12,<3.15`이며, CI는 3.12로 실행한다.

| 항목 | 확인 내용 | 근거 |
|---|---|---|
| 실행 진입점 | `opsctl`, `factory-engine`, `factory-mcp`, `factory-bridge` 4개 | `pyproject.toml` `[project.scripts]` |
| 테스트 | unittest, `tests/` 아래 17개 테스트 파일과 `support.py` | `.github/workflows/ci.yml` |
| CI | Ubuntu와 Windows에서 `uv sync --locked`, unittest, `uv build` 실행 | `.github/workflows/ci.yml` |
| 배포 | `uv tool install git+...`로 설치, macOS는 launchd plist 사용 | `README.md`, `deploy/macos/` |
| lint, typecheck | 프로젝트 설정 없음. CI도 실행하지 않음 | `pyproject.toml`, CI 파일 |
| Agent 지침 | 저장소 안에 AGENTS.md, CLAUDE.md, 하위 디렉터리 지침이 없었음 | 파일 검색 |

### 1.2 문서 구성

문서는 이미 역할별로 구분되어 있었다. 예를 들어 결정 기록은 `docs/decisions/`, 구현 계획은 `docs/plans/`, 운영 절차는 `docs/runbooks/`, 인수인계는 `docs/handover/`, ACP 연동 자료는 `docs/acp/`에 있다. 또한 승인된 전체 구현 계획은 oh-my-codex 도구 위치인 `.omx/plans/`에 있고, README가 이 문서를 연결한다. 정리 전 추적 문서의 상대 링크 33개를 검사했고, 끊어진 링크는 없었다. 따라서 문서 이동이나 통합이 필요한 중복 문서는 발견하지 못했다.

### 1.3 발견한 문제

1. oh-my-claudecode 플러그인의 세션 상태 폴더(`.omc/`)가 결정 기록 폴더 `docs/acp/council/2026-10-03_discord-multiuser/`와 `tests/` 안에 생성되어 있었다. 두 폴더는 untracked 상태였다.
2. hatchling sdist는 `.gitignore`에 없는 untracked 파일도 포함한다. 따라서 정리 전 로컬 `uv build`의 sdist 105개 파일에는 위 상태 파일과 루트 `.omc/`가 포함되었다. 반면 CI는 깨끗한 checkout에서 빌드하므로 이 문제가 CI 산출물에는 나타나지 않는다.
3. README는 설치 명령을 3개로 설명했지만, 실제 진입점은 `factory-bridge`를 포함해 4개였다.
4. Agent를 위한 작업 지도 문서가 없었다.
5. Windows 개발 엔진(`factory-engine.exe`, PID 40456)이 `.venv`의 실행 파일을 사용하는 중이었다. 따라서 `uv run`의 자동 동기화가 파일 교체에 실패했고, 이번 작업의 검증은 `--no-sync`로 실행했다. 이 실패에서 `.venv`의 패키지 상태는 바뀌지 않았다.

### 1.4 조사하지 못한 범위

- `.factory/`: 실행 중인 엔진의 상태와 키(`.factory/private/`)를 포함하므로 디렉터리 이름만 확인하고 파일 내용은 읽지 않았다.
- `.venv/`, `.ruff_cache/`, `__pycache__/`, `.git/`: 의존성과 캐시이므로 조사하지 않았다.
- 저장소 밖에서 이 저장소 경로를 호출하는지는 확인하지 못했다. 예를 들어 Hermes 프로필, Mac mini 설정, 다른 Claude 세션의 작업 디렉터리는 범위 밖이다.

## 2. 정리 원칙

이 저장소는 이미 표준적인 Python 구성(`src/` 레이아웃, 독립 `tests/`, 역할별 `docs/`)을 따르고 있다. 따라서 새 폴더 구조를 도입하지 않고, 다음 내부 관례를 적용했다. 이 관례는 이번 작업의 제안이며 Python 또는 hatchling의 공식 규칙이 아니다.

- 도구가 자동으로 만든 상태 파일은 소스, 테스트, 결정 기록 폴더 안에 두지 않는다.
- 공식 위치가 정해진 파일(`pyproject.toml`, `uv.lock`, `.github/workflows/`, `src/opsctl/migrations/`)은 이동하지 않는다.
- 도구가 탐색하는 위치에 있는 문서(`.omx/plans/`)는 참조가 유효하므로 원위치에 둔다.
- 현행 설명은 README와 기존 docs 문서가 원본이며, AGENTS.md는 이 문서들을 연결하는 역할만 한다.
- ignored 상태의 런타임 산출물은 검토 폴더로 옮기면 untracked로 노출되므로 원위치에 보류한다.

## 3. 실행 내역

### 3.1 변경 묶음 1: 도구 상태 파일 격리

| 원래 경로 | 현재 경로 | 파일 수 | 해시 |
|---|---|---|---|
| `docs/acp/council/2026-10-03_discord-multiuser/.omc/` | `_DELETE_REVIEW/20261003-232745/candidates/docs/acp/council/2026-10-03_discord-multiuser/.omc/` | 6 | 6건 일치 |
| `tests/.omc/` | `_DELETE_REVIEW/20261003-232745/candidates/tests/.omc/` | 1 | 1건 일치 |

두 폴더는 untracked였으므로 Git에 삭제로 표시되지 않는다. 또한 council 폴더의 상태 파일을 만든 세션 1827e68a는 2026-10-03T10:40:41Z에 종료되었다. 파일을 옮겼을 뿐이므로 디스크 사용량은 줄지 않았다.

### 3.2 변경 묶음 2: 문서와 설정

| 파일 | 변경 | 원본 보관 |
|---|---|---|
| `README.md` | 설치 명령 개수를 4개로 수정하고 `factory-bridge`를 추가했다. 또한 AGENTS.md 연결 문장 1개를 추가했다. | `_DELETE_REVIEW/20261003-232745/originals/README.md` (해시 일치) |
| `pyproject.toml` | `[tool.hatch.build.targets.sdist]`에 `exclude = ["/_DELETE_REVIEW"]`를 추가했다. 의존성과 lockfile은 변경하지 않았다. | `_DELETE_REVIEW/20261003-232745/originals/pyproject.toml` (해시 일치) |
| `AGENTS.md` | 새로 작성했다. 읽는 순서, 핵심 경로, 금지 사항, 검증 방법, 문서 위치 관례만 담았다. | 신규 파일 |
| `_DELETE_REVIEW/20261003-232745/README.md` | 검토 보관소 안내를 새로 작성했다. | 신규 파일 |

최종 diff는 다음과 같다.

```diff
--- a/README.md
+++ b/README.md
@@ -5 +5 @@
-The approved implementation plan is in [.omx/plans/software-factory-mcp-implementation-plan-v0.1.md](.omx/plans/software-factory-mcp-implementation-plan-v0.1.md).
+The approved implementation plan is in [.omx/plans/software-factory-mcp-implementation-plan-v0.1.md](.omx/plans/software-factory-mcp-implementation-plan-v0.1.md). AI agents working in this repository start from [AGENTS.md](AGENTS.md).
@@ -40 +40 @@
-This installs three commands: `opsctl` (operator CLI), `factory-engine` (the durable engine) and `factory-mcp` (the stdio MCP adapter). The repository is private, ...
+This installs four commands: `opsctl` (operator CLI), `factory-engine` (the durable engine), `factory-mcp` (the stdio MCP adapter) and `factory-bridge` (the HTTP bridge used behind the ACP gateway, see step 5). The repository is private, ...
--- a/pyproject.toml
+++ b/pyproject.toml
@@ -28,0 +29,4 @@
+[tool.hatch.build.targets.sdist]
+# Repository cleanup review area; never part of a source distribution.
+exclude = ["/_DELETE_REVIEW"]
+
```

### 3.3 변경 전후 핵심 트리

변경 전:

```text
.github/workflows/ci.yml
.omx/plans/                     # 승인된 구현 계획
README.md, pyproject.toml, uv.lock
deploy/macos/
docs/
  acp/council/2026-10-03_discord-multiuser/
    .omc/                       # 도구 상태 (untracked)
  decisions/ handover/ plans/ runbooks/ reviews/(untracked)
scripts/
src/opsctl/  src/opsctl/migrations/
tests/
  .omc/                         # 도구 상태 (untracked)
```

변경 후:

```text
.github/workflows/ci.yml
.omx/plans/
AGENTS.md                       # 신규
README.md, pyproject.toml, uv.lock
_DELETE_REVIEW/20261003-232745/ # 신규, 삭제 검토 보관소
  README.md
  candidates/docs/acp/council/2026-10-03_discord-multiuser/.omc/
  candidates/tests/.omc/
  originals/README.md
  originals/pyproject.toml
deploy/macos/
docs/
  acp/council/2026-10-03_discord-multiuser/   # 추적 파일 10개만 남음
  decisions/ handover/ plans/ runbooks/ reviews/(untracked, 변경 없음)
  maintenance/repository-cleanup/20261003-232745/   # 신규, 이 기록
scripts/
src/opsctl/  src/opsctl/migrations/
tests/
```

### 3.4 보류와 유지 항목

다음 항목은 변경하지 않았다. 상세 근거는 MANIFEST.csv의 M-015 이후 행에 있다.

| 경로 | 분류 | 이유 |
|---|---|---|
| `.omc/` (루트) | HOLD | 현재 세션의 플러그인이 사용 중이다. 또한 로컬 sdist에 포함되므로 `.gitignore`에 `.omc/`를 추가할지 사람이 결정해야 한다. |
| `.factory/` | HOLD | 실행 중인 엔진의 상태, 키, 과거 수용 시험 산출물을 포함한다. 민감정보 의심 경로이므로 내용을 읽지 않았다. |
| `acceptance-local/` | HOLD | ignored 수용 시험 산출물이며 중첩 Git 저장소를 포함한다. 참조를 찾지 못했지만 수동 사용 가능성을 배제하지 못했다. |
| `.web/_verify/` | HOLD | ignored 화면 검증 산출물이다. 다른 도구의 출력 위치일 수 있다. |
| `dist/` | KEEP | 재생성 가능한 ignored 빌드 산출물이다. |
| `.omx/plans/...v0.1.md` | KEEP | README와 AGENTS.md가 연결하는 승인 계획이다. `docs/plans/`로 옮길지는 사람이 결정한다. |
| `docs/reviews/2026-10-03_hermes-acp-operation-check.md` | KEEP | 작업 전에 존재한 사용자의 커밋 전 문서다. |
| `docs/acp/T-013_...초안.md` | KEEP | 결정 기록과 인수인계 문서가 참조하는 현행 초안이다. |
| `src/opsctl/migrations/`, `uv.lock` | KEEP | 보호 대상이다. |

## 4. 문서 통합 근거

이번 작업에서는 문서를 통합하지 않았다. 문서마다 대상(사람 운영자, Mac mini 인수자, ACP 저장소)과 상태(승인 계획, 진행 기록, 제안 ADR, draft 스펙)가 다르고, 같은 주제를 중복 설명하는 현행 문서를 찾지 못했기 때문이다. 반면 README의 설치 명령 개수는 `pyproject.toml`과 충돌했으므로, 실제 설정을 근거로 README를 수정했다.

## 5. 검증 결과

| 검사 | 명령 | 결과 | 범위와 한계 |
|---|---|---|---|
| 단위 테스트 (변경 전) | `uv run --no-sync python -m unittest discover -s tests` | PASS: 136개 실행, 2개 건너뜀 | 2개는 Unix 전용 테스트다. `--no-sync`는 실행 중인 엔진 때문에 사용했다. |
| 단위 테스트 (변경 후) | 같은 명령 | PASS: 136개 실행, 2개 건너뜀 | 테스트 발견 수가 136개로 같다. |
| lockfile 일치 | `uv lock --check` | PASS (변경 전후) | 의존성 해석 결과만 확인한다. |
| 빌드 | `uv build --out-dir <scratch>` | PASS (변경 전후) | `dist/`를 덮어쓰지 않도록 임시 경로를 사용했다. |
| sdist 제외 | sdist 파일 목록 비교 | PASS: 105개에서 101개, `_DELETE_REVIEW` 0건 | 루트 `.omc/`는 변경 전후 모두 포함된다(HOLD 항목). |
| wheel 내용 | wheel 파일 수 비교 | PASS: 36개로 동일 | |
| 문서 링크 | 상대 링크 검사 스크립트 | PASS: 추적 문서와 신규 문서 링크 모두 유효 | 외부 URL과 앵커는 검사하지 않았다. |
| 이동 파일 해시 | SHA-256 비교 | PASS: 7건 일치 | |
| 편집 원본 보관 | SHA-256 비교 | PASS: 2건 일치 | |
| Git 상태 | `git status --porcelain=v1` | PASS: 수정 2건(README.md, pyproject.toml), 신규 untracked 3건, staged 0건 | 작업 전 staged와 수정 파일은 없었다. 사용자 untracked 파일 `docs/reviews/`는 그대로 있다. |
| ruff | `ruff check src tests scripts` | BASELINE_FAIL: 변경 전후 모두 24건(E702 20건, E731 4건) | 프로젝트 설정이 없고 CI도 실행하지 않는 전역 도구 결과다. Python 파일은 변경하지 않았다. |
| mypy | 실행하지 않음 | NOT_RUN | 프로젝트에 mypy 설정이 없고 CI도 실행하지 않는다. |
| CI 실제 실행 | 실행하지 않음 | NOT_RUN | push하지 않았으므로 GitHub Actions의 Ubuntu와 Windows 결과는 확인하지 못했다. |
| `uv sync --locked` | 실행하지 않음 | NOT_RUN | 실행 중인 엔진이 `.venv` 실행 파일을 사용하므로 동기화가 실패한다. 이 실패는 이번 작업과 무관하다. |

작업 중 루트 `.omc/state/last-tool-error.json`이 새로 생성되었다. 이 파일은 플러그인이 기록한 것이며 이번 정리 작업의 변경이 아니다.

테스트 통과는 이동한 파일이 불필요하다는 증명이 아니다. 따라서 모든 후보의 검토 상태는 `PENDING_HUMAN_REVIEW`로 유지한다.

## 6. 미해결 위험과 사람이 확인할 사항

1. `_DELETE_REVIEW/20261003-232745/candidates/`의 7개 파일을 삭제할지 결정해야 한다. council 폴더의 상태 파일에는 당시 작업 대화의 요약이 들어 있을 수 있다.
2. 루트 `.omc/`를 `.gitignore`에 추가할지 결정해야 한다. 추가하지 않으면 로컬 `uv build`의 sdist에 플러그인 상태 파일이 계속 포함된다.
3. `.factory/`의 과거 수용 시험 폴더(live-coding-*, restore-acceptance-*, upgrade-restore-*, e2e-source, demo-source)는 엔진을 멈춘 뒤 보존 여부를 판단해야 한다.
4. `acceptance-local/`와 `.web/_verify/`의 보존 여부를 판단해야 한다.
5. `docs/reviews/` 문서를 커밋할지, 그리고 README나 implementation-progress에서 연결할지 결정해야 한다.
6. 승인 계획을 `.omx/plans/`에 계속 둘지 `docs/plans/`로 옮길지 결정해야 한다.
7. 이번 변경은 stage, commit, push하지 않았다.

## 7. 사람 결정 이후 처리 (2026-10-03)

사용자가 채팅에서 2가지를 요청했다. 먼저 `.gitignore`에 `.omc/`를 추가하고 커밋하도록 요청했고, 다음으로 삭제가 필요한 항목을 삭제하도록 요청했다. 따라서 다음과 같이 처리했다.

- `.gitignore` 마지막 줄에 `.omc/`를 추가했다. 그 결과 루트 `.omc/`는 ignored 상태가 되었고, 이후 로컬 sdist에도 포함되지 않는다. 6절의 2번 항목은 이 조치로 해결되었다.
- `_DELETE_REVIEW/20261003-232745/candidates/`의 7개 파일(MANIFEST M-001~M-007)을 영구 삭제했다. 이 파일은 원래 untracked였으므로 Git 이력에도 남지 않으며 복원할 수 없다. 원래 내용의 SHA-256은 MANIFEST.csv에 남아 있다. 6절의 1번 항목은 이 조치로 해결되었다.
- `originals/`는 삭제하지 않았다. 이 폴더는 삭제 후보가 아닌 복원 자료이기 때문이다. 다만 편집 전 원본은 커밋 `5e2bab2`의 Git 이력에도 있으므로, 이번 정리를 커밋한 뒤에는 사람이 폴더 보존 여부를 결정할 수 있다.
- HOLD 항목(`.factory/`, `acceptance-local/`, `.web/_verify/`)은 삭제 근거가 확인되지 않았으므로 삭제하지 않았다.
- 커밋에는 `.gitignore`, `README.md`, `pyproject.toml`, `AGENTS.md`, `docs/maintenance/`만 포함했다. 사용자 문서 `docs/reviews/`와 `_DELETE_REVIEW/`는 커밋하지 않았다. 이 결과는 커밋 `5b50104`이다.
- 이후 사용자가 `_DELETE_REVIEW/` 폴더 삭제를 요청했다. 따라서 남아 있던 `README.md`와 `originals/`의 편집 전 원본 2개를 포함해 폴더 전체를 영구 삭제했다. 이 폴더는 untracked였으므로 Git 이력에 남지 않는다. 다만 편집 전 원본은 커밋 `5e2bab2`에 있으므로, [RESTORE.md](RESTORE.md)의 복원 방법을 Git 이력 기준으로 고쳤다.
- `pyproject.toml`의 sdist 제외 규칙 `/_DELETE_REVIEW`는 남겨 두었다. 대상 폴더가 없으면 이 규칙은 빌드에 영향을 주지 않으며, 다음 정리 작업에서 같은 폴더를 다시 사용할 수 있다.
