# Mac mini 배포 인수인계

작성일: 2026-10-03
기준 커밋: `main`의 최신 커밋. 이 문서를 받은 시점에 `git log -1`로 확인한다.
대상: Mac mini(orchard)에 Software Factory를 설치하고 수용 시험을 진행하는 운영자와 Mac mini에서 실행하는 Claude Code

## 1. 현재 상태 요약

지금까지의 개발과 시험은 운영자의 Windows 11 PC에서 진행했다. 따라서 Mac mini에는 아직 아무것도 설치되어 있지 않다. 또한 Windows의 엔진은 개발 모드(`development: true`)로 실행 중이고, Mac 전용 기능(launchd, Unix 소켓, peer UID 확인)은 단위 시험으로만 확인했다.

| 구분 | 상태 | 위치 |
|---|---|---|
| 소스 | 계획한 구현 범위 완료, 시험 136개 중 134개 통과, 2개는 Unix 전용이라 Windows에서 건너뜀 | `main` 브랜치 |
| Windows 개발 엔진 | 실행 중(launcher PID 40456, engine PID 24620), 개발 모드, named pipe IPC | 운영자 Windows PC |
| Windows Hermes | 로컬 Hermes 0.21.5 프로필에 `software_factory` 등록, 도구 7개 확인 | 운영자 Windows PC |
| GitHub 테스트 저장소 | `verydeeeeplearning/factory-sandbox`(비공개), CI 통과, 수용 시험용 버그 Issue #1 | GitHub |
| GitHub App | `sw-factory-verydeeeeplearning`, App ID `5173017`, 설치 ID `167450393`, `factory-sandbox`에만 설치 | GitHub |
| GitHub App 비공개 키 | 운영자 Windows PC의 `Downloads\sw-factory-verydeeeeplearning.2026-10-03.private-key.pem` | 6절 참조 |
| ACP 연동 | Software Factory 쪽 브리지 구현 완료, ACP 쪽은 T-013 초안 단계 | `docs/acp/T-013_소프트웨어_팩토리_연동_초안.md` |
| Discord 다중 사용자 | council 결정 완료, 1단계는 읽기 도구만 공개 | `docs/acp/council/2026-10-03_discord-multiuser/` |

## 2. 먼저 알아야 하는 제약

1. **엔진은 개발 모드에서만 작업을 실행한다.** `development: false`인 엔진은 모든 Job을 `SANDBOX_UNAVAILABLE`로 거부한다(`src/opsctl/engine.py` `execute`). 또한 컨테이너 작업자 프로필도 아직 실행되지 않는다(`src/opsctl/worker.py` `execute_direct`). 따라서 Mac mini에서도 `development: true`로 설치하고, S12, S13 격리 시험 결과를 기록한 뒤 운영 모드 전환을 별도로 결정해야 한다. 운영 모드로 전환하는 코드 경로는 아직 없다.
2. **운영 배포(Release)는 꺼져 있다.** 모든 Release 환경은 `enabled: false`로 시작하고, 릴리스 게이트 ADR의 수용 근거가 생기기 전에는 켜지 않는다.
3. **Codex 작업자는 현재 코드 수정에 실패한다.** Codex CLI 0.157.1이 자기 패치를 거부하는 문제가 해결되지 않았다(`.factory/live-coding-diagnosis.json`). 따라서 `factory-sandbox`의 작업자는 Claude로 설정한다.
4. **ACP와 Discord 경로는 ACP 저장소 반영 후에만 시험할 수 있다.** 이번 Mac 작업에서는 Software Factory 단독 설치, 브리지 단독 시험, Colima VM 주소 측정까지만 진행할 수 있다.
5. **Windows 개발 엔진의 상태는 옮기지 않는다.** Windows의 Job과 산출물은 개발 시험 기록이다. Mac mini는 빈 상태에서 시작한다.

## 3. 계정과 경로

| 항목 | 값 | 비고 |
|---|---|---|
| 엔진 사용자 | `agentops`(비root) | 엔진, 작업자 CLI, GitHub App 키 소유 |
| 브리지 사용자 | `factorybridge`(비root, 엔진 사용자와 달라야 함) | 브리지 실행, origin 토큰 소유 |
| 소스와 실행 파일 | `/opt/factory/src`, 실행 파일은 `/opt/factory/src/.venv/bin/` | 두 사용자가 읽고 실행할 수 있어야 함 |
| 엔진 설정 | `/opt/factory/settings.yaml` | 엔진 사용자만 쓰기 |
| 엔진 상태 | `/var/db/software-factory` | 엔진 사용자 소유 |
| 프로젝트 파일 | `/opt/factory/projects/*.yaml` | |
| GitHub App 키 | `/Users/agentops/.config/software-factory/github-app.pem`(0600) | |
| 테스트 저장소 clone | `/Users/agentops/repos/factory-sandbox` | `origin`이 `allowed_remote`와 정확히 같아야 함 |
| origin 토큰 | `/Users/factorybridge/origin.token`(0600) | ACP에는 `MCP_ORIGIN_TOKEN_FACTORY`로 같은 값 전달 |

경로는 권장값이다. 다른 경로를 쓰면 아래 명령과 프로젝트 파일의 경로를 함께 바꿔야 한다.

## 4. 비밀 값 목록

비밀 값은 저장소, 채팅, 문서, 로그에 쓰지 않는다. 또한 이메일, 메신저, 클라우드 공유 폴더로 옮기지 않는다.

| 비밀 | 만드는 곳 | 보관 위치 | 회전 방법 |
|---|---|---|---|
| GitHub App 비공개 키 | GitHub App 설정 화면 | 3절 키 경로 | 새 키 생성, 파일 교체, 이전 키 삭제 |
| 브리지 origin 토큰 | Mac에서 `factorybridge`가 생성 | 3절 토큰 경로와 ACP 비밀 | `docs/runbooks/acp-integration.md` 2절 |
| 백업 키 | Mac에서 생성 | 백업 폴더와 다른 위치 | `docs/runbooks/backup-and-restore.md` |
| Claude Code 로그인 | `agentops` 계정에서 `claude` 로그인 | Claude Code 자체 저장소 | 재로그인 |
| GitHub CLI 로그인 | `agentops` 계정에서 `gh auth login` | gh 자체 저장소 | 재로그인 |

Windows의 IPC 키(named pipe 인증)는 Windows 전용이므로 Mac mini로 옮기지 않는다.

## 5. Mac mini 설치 순서

명령 중 `sudo`, 로그인, 비밀번호, 키 파일 이동은 운영자가 직접 실행한다. 나머지는 Mac mini의 Claude Code가 안내하거나 실행할 수 있다.

### 5.1 사전 확인

- macOS 관리자 계정, Homebrew, Colima와 ACP compose 스택이 실행 중인지 확인한다.
- 도구를 설치한다: `brew install git gh uv gitleaks`. Python 3.12는 uv가 준비한다.

### 5.2 사용자 생성(운영자)

`agentops`, `factorybridge` 비root 사용자를 만든다. 예를 들어 시스템 설정의 사용자 화면이나 `sudo sysadminctl -addUser`를 사용한다. 그다음 두 사용자의 숫자 UID를 기록한다(`id -u agentops`, `id -u factorybridge`).

### 5.3 소스 설치

```bash
sudo mkdir -p /opt/factory/projects
sudo git clone https://github.com/verydeeeeplearning/software-factory-mcp.git /opt/factory/src
cd /opt/factory/src && sudo uv sync --frozen
sudo chmod -R a+rX /opt/factory/src
```

저장소가 비공개이므로 clone하는 계정의 Git에 읽기 권한이 필요하다. 설치 후 `uv run --no-sync python -m unittest discover -s tests`로 전체 시험을 실행한다. Unix 전용 시험 2개를 포함해 모두 통과해야 한다.

### 5.4 엔진 설정

```bash
sudo /opt/factory/src/.venv/bin/opsctl --config /opt/factory/settings.yaml init --development
```

생성된 파일에 다음 항목을 추가하거나 고친다. 값의 형식은 `src/opsctl/models.py`의 `Settings`가 기준이다.

```yaml
state_dir: /var/db/software-factory
development: true
principals:
  - {principal_id: acp-gateway, roles: [engineering], peer_uids: [<factorybridge UID>]}
projects:
  - /opt/factory/projects/factory-sandbox.yaml
```

- `principal: local-operator`는 엔진 소유자(운영자) principal이다. 바꾸지 않는다.
- `acp-gateway`에는 `operator` 역할을 주지 않는다(`docs/runbooks/acp-integration.md` 1절).
- 설정 파일과 상태 폴더의 소유자를 `agentops`로 바꾼다.

### 5.5 작업자 로그인과 키 배치(운영자)

1. `agentops` 계정으로 로그인한 터미널에서 `claude`를 실행해 구독 계정으로 로그인한다. `claude auth status`에서 구독 로그인(`claude.ai`)으로 표시되어야 한다. API 키 환경 변수는 작업자가 거부한다.
2. 같은 계정에서 `gh auth login`을 실행한다. 이 로그인은 `factory-sandbox` clone에만 사용한다.
3. GitHub App 키를 6절 방법으로 옮긴 뒤 배치한다.

```bash
sudo install -d -o agentops -g staff -m 700 /Users/agentops/.config/software-factory
sudo install -o agentops -g staff -m 600 <옮긴 pem 파일> /Users/agentops/.config/software-factory/github-app.pem
```

### 5.6 테스트 저장소와 프로젝트 등록

```bash
sudo -u agentops git clone https://github.com/verydeeeeplearning/factory-sandbox.git /Users/agentops/repos/factory-sandbox
```

`docs/runbooks/github-app-setup.md` 6절의 프로젝트 파일을 `/opt/factory/projects/factory-sandbox.yaml`로 저장한다. App ID와 설치 ID는 이미 채워져 있다.

### 5.7 브리지 토큰(운영자, `factorybridge` 계정)

```bash
sudo -u factorybridge sh -c 'umask 077 && python3 -c "import secrets; print(secrets.token_urlsafe(48))" > /Users/factorybridge/origin.token'
```

### 5.8 launchd 설치

`docs/runbooks/acp-integration.md` 3절의 `opsctl install` 명령을 실행한다. 이때 실행 파일 경로는 `/opt/factory/src/.venv/bin/factory-engine`, `/opt/factory/src/.venv/bin/factory-bridge`로 바꾼다. `--bridge-host`는 5.10절에서 측정한 주소를 사용하고, 측정 전에는 `127.0.0.1`로 설치한다. 그다음 관리자 권한으로 서비스를 시작한다.

```bash
sudo launchctl bootstrap system /Library/LaunchDaemons/com.software-factory.engine.plist
sudo launchctl bootstrap system /Library/LaunchDaemons/com.software-factory.bridge.plist
/opt/factory/src/.venv/bin/opsctl --config /opt/factory/settings.yaml doctor --project factory-sandbox
```

`doctor`는 `DEVELOPMENT` 상태와 격리 관련 차단 사유 1개를 보고해야 한다. 작업자 로그인, GitHub, 프로젝트 문제는 같은 보고서에 나타난다.

### 5.9 브리지 단독 시험(A01, A02)

```bash
sudo -u factorybridge /opt/factory/src/.venv/bin/python /opt/factory/src/scripts/accept_acp_bridge.py \
  --url http://127.0.0.1:8765/mcp --token-file /Users/factorybridge/origin.token \
  --evidence /tmp/acp-bridge-acceptance.json
```

결과의 `passed`가 `true`여야 한다. 증거 파일에는 토큰 값이 기록되지 않는다.

### 5.10 Colima VM 주소 측정

Colima VM 안에서 호스트의 브리지에 접근할 수 있는 주소를 찾는다. 예를 들어 `colima ssh -- curl -s -o /dev/null -w '%{http_code}' http://<후보 주소>:8765/mcp`가 401을 반환하면 접근할 수 있는 주소다. 후보는 `host.lima.internal`이 가리키는 주소와 VM 네트워크의 게이트웨이 주소다. 그 주소가 VM 밖(같은 LAN의 다른 기기)에서는 접근되지 않는 것도 확인한다. 측정한 주소와 Host 헤더 값은 ADR 열린 질문과 T-013 초안에 기록하고, 브리지를 그 주소로 다시 설치한다.

## 6. GitHub App 키 이전

1. 운영자 Windows PC의 `Downloads\sw-factory-verydeeeeplearning.2026-10-03.private-key.pem`을 USB, AirDrop, `scp` 중 하나로 Mac mini에 직접 옮긴다.
2. Mac mini에서 5.5절 명령으로 배치한다.
3. Windows의 원본과 Mac의 임시 복사본을 삭제한다.
4. GitHub App 설정 화면에는 지문이 있는 키 1개와 'generating'으로 표시된 항목 1개가 있다. 배치한 키의 지문을 확인한 뒤, 사용하지 않는 항목을 삭제한다. 지문은 키 내용을 출력하지 않고 다음 명령으로 확인할 수 있다.

```bash
sudo -u agentops sh -c 'openssl rsa -in /Users/agentops/.config/software-factory/github-app.pem -pubout -outform DER 2>/dev/null | openssl sha256 -binary | openssl base64'
```

출력이 GitHub 화면의 `SHA256:` 뒤 값과 같아야 한다.

## 7. 수용 시험 순서

결과는 `docs/runbooks/acceptance.md`의 해당 행에 기록하고, 증거 파일 경로와 PR, CI URL을 함께 적는다.

| 순서 | 시험 | 내용 | 참조 |
|---|---|---|---|
| 1 | S01, S18 | launchd 설치, 재실행 시 `ALREADY_PREPARED`, doctor | `install-upgrade-uninstall.md` |
| 2 | A01, A02, A05 | 브리지 토큰 거부, 도구 7개, launchd 설치 | 5.9절 |
| 3 | S04 | Issue #1로 계획, 계획 Issue에서 `/factory-approve`, 구현, Draft PR, `test` CI 통과 | `github-app-setup.md` 7절 |
| 4 | S07, S19 | 응답 유실 복구, 토큰 만료와 GitHub 오류 | `approval-and-publication.md` |
| 5 | S12, S13 | 작업자와 브리지 계정에서 금지된 파일 읽기와 쓰기, 엔진 우회 시도 | `acceptance.md` 마지막 절 |
| 6 | S02, S03, S09 | 구독 경로, 5초 응답, 엔진 중단 복구 | `acceptance.md` |
| 7 | VM 주소 | 5.10절 | ADR 7절 |

A06~A08과 Discord 시험(council A-1~A-4)은 ACP 저장소에 T-013이 반영된 뒤 진행한다.

## 8. 남은 결정과 외부 작업

| 항목 | 상태 | 담당 |
|---|---|---|
| T-013 ACP 반영 | 초안 완료, ACP 저장소 반영과 승인 필요 | 운영자 |
| 나머지 사용자 3명의 ACP 계정과 TOTP | 확인 필요 | 운영자 |
| 채팅 모델 자격 | Codex Pro 요금제 OAuth 사용, 약관 위험 수용(2026-10-03) | 결정 완료 |
| 운영 모드 전환 | 코드 경로 없음. S12, S13 결과를 보고 결정 | 운영자와 개발 |
| Codex 작업자 패치 거부 | 미해결. 현재 Claude 작업자로 진행 | 개발 |
| F1 서명 호출자 단언 | 2단계. 쓰기 수요가 관찰된 뒤 착수 | 개발 |

## 9. Windows 개발 환경 정리

Mac mini의 수용 시험이 끝나기 전에는 Windows 개발 엔진을 그대로 둔다. 시험이 끝나면 다음 순서로 정리한다. 먼저 `opsctl stop`으로 엔진을 멈춘다. 다음으로 `opsctl hermes-unregister`로 Windows Hermes 프로필의 `software_factory` 항목을 제거한다. 마지막으로 `.factory/` 아래의 개발 상태를 보관할지 운영자가 결정한다. 이 정리 작업은 되돌리기 어려우므로 운영자 확인 후에만 진행한다.

## 10. Mac mini의 Claude Code에 전달할 시작 지시

Mac mini에서 `/opt/factory/src`를 열고 Claude Code를 시작한 뒤 다음 내용을 전달한다.

```text
docs/handover/macmini-deployment.md를 읽고 5절부터 순서대로 Mac mini 설치를 진행해 줘.
sudo, 로그인, 비밀번호, 키 파일 이동은 내가 직접 실행할 테니 명령만 안내해 줘.
각 단계가 끝나면 결과를 확인하고, 수용 시험 결과는 docs/runbooks/acceptance.md에 기록해 줘.
비밀 값(키, 토큰)은 화면에 출력하거나 파일 내용을 읽지 마.
커밋과 push는 내가 요청할 때만 해 줘.
```
