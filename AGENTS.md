# AGENTS.md

이 파일은 이 저장소에서 작업하는 AI 에이전트를 위한 짧은 작업 지도다. 상세 설명은 아래에 연결한 문서에서 관리하므로, 이 파일에는 내용을 복제하지 않는다.

## 읽는 순서

1. [README.md](README.md): 제품 목적, 설치와 실행 방법, 현재 구현 범위를 설명한다.
2. [docs/implementation-progress.md](docs/implementation-progress.md): 실제 구현과 검증 상태, 실행 중인 엔진 정보, 남은 작업을 기록한다.
3. [승인된 구현 계획](.omx/plans/software-factory-mcp-implementation-plan-v0.1.md): 전체 목표와 단계를 정의한다. 이 문서는 계획이므로 완료 상태의 근거로 사용하지 않는다.
4. 작업 주제에 맞는 문서를 읽는다. 결정 기록은 [docs/decisions/](docs/decisions/), 진행 중인 계획은 [docs/plans/](docs/plans/), 운영 절차는 [docs/runbooks/](docs/runbooks/), ACP 연동 자료는 [docs/acp/](docs/acp/)에 있다.
5. Mac mini 배포 작업은 [docs/handover/macmini-deployment.md](docs/handover/macmini-deployment.md)에서 시작한다.

## 핵심 경로

| 경로 | 내용 |
|---|---|
| `src/opsctl/` | 엔진, CLI, MCP 서버, HTTP 브리지 소스다. 실행 진입점 4개는 `pyproject.toml`의 `[project.scripts]`에 정의되어 있다. |
| `src/opsctl/migrations/` | SQLite 스키마 migration이다. `state.py`가 번호 순서로 적용하므로, 기존 파일의 이름과 내용을 변경하지 않는다. |
| `tests/` | unittest 테스트다. 공통 도구는 `tests/support.py`에 있다. |
| `scripts/` | 수용 시험, smoke 시험, 데모 생성 스크립트다. |
| `deploy/macos/` | launchd 서비스 정의다. |
| `docs/maintenance/` | 저장소 정리 기록이다. |

## 금지 사항

- `.factory/`는 로컬 엔진의 상태, 작업 공간, 백업을 보관하고 실행 중인 엔진이 사용한다. 따라서 이 디렉터리를 이동하거나 삭제하지 않으며, `.factory/private/`의 키 파일을 읽거나 출력하지 않는다.
- `.env`, 인증서, 개인키, 토큰 파일을 저장소에 추가하지 않는다.
- `_DELETE_REVIEW/`는 사람이 삭제 여부를 검토하는 보관소다. 따라서 내부 파일을 실행하거나 현재 구현과 문서의 근거로 사용하지 않는다.
- 차단되거나 실패한 실제 실행을 문서나 테스트에서 성공으로 기록하지 않는다.

## 검증 방법

CI(`.github/workflows/ci.yml`)와 같은 명령을 사용한다.

```bash
uv sync --locked --python 3.12
uv run python -m unittest discover -s tests -v
uv build
```

Windows 개발 엔진이 `.venv`의 실행 파일을 사용하는 동안에는 `uv sync`가 파일을 교체하지 못해 실패할 수 있다. 이 경우 `uv run --no-sync python -m unittest discover -s tests -v`로 테스트를 실행한다. 또한 `uv build`는 기존 `dist/`의 파일을 덮어쓰므로, 확인 목적의 빌드는 `uv build --out-dir <임시 경로>`로 실행한다. 이 저장소에는 ruff와 mypy 설정이 없고, CI도 두 검사를 실행하지 않는다.

## 문서 위치 관례

새 결정 기록은 `docs/decisions/`에, 새 구현 계획은 `docs/plans/PLAN_<기능>.md`에, 운영 절차는 `docs/runbooks/`에 작성한다. 또한 같은 주제의 현행 설명은 대표 문서 1곳에서 관리하고 다른 문서에서는 링크한다.
