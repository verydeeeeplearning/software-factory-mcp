# 복원 안내 20261003-232745

이 문서는 실행 ID 20261003-232745의 정리 작업을 역순으로 되돌리는 방법을 설명한다. 명령은 저장소 루트에서 Git Bash 기준으로 실행한다. 원래는 `_DELETE_REVIEW/20261003-232745/originals/`의 보관본으로 복원하도록 했다. 그러나 2026-10-03 사용자 요청으로 `_DELETE_REVIEW/` 전체를 삭제했으므로, 편집 파일은 정리 직전 커밋 `5e2bab2`의 Git 이력으로 복원한다. 정리 결과는 커밋 `5b50104`에 있다.

## 공통 중단 조건

다음 중 하나에 해당하면 해당 단계를 중단하고 사람이 판단해야 한다.

- 되돌릴 파일의 현재 SHA-256이 [MANIFEST.csv](MANIFEST.csv)의 `sha256_after`와 다르다. 이 경우 정리 이후에 다른 변경이 생긴 것이므로 덮어쓰지 않는다.
- Git 이력에서 꺼낸 원본의 SHA-256이 MANIFEST.csv의 `sha256_before`와 다르다.

## 1단계: 편집 파일 되돌리기 (MANIFEST M-008, M-009)

먼저 현재 파일의 해시를 확인한다.

```bash
sha256sum README.md pyproject.toml
```

결과가 다음 값과 같을 때만 진행한다.

- `README.md`: `261facb1a1531e8b193d14a527a96d897350b68599d31e1ecf8f470bad4ce1b6`
- `pyproject.toml`: `34cc4858a9e5e9fde89783cc1a1369be022fa7c7b0f337dff9e9444f023a2929`

다음으로 Git 이력의 원본 해시를 확인한다. 정리 전 작업 폴더의 `README.md`는 LF 줄바꿈이었고, `pyproject.toml`은 CRLF 줄바꿈이었다(`core.autocrlf=true`). 반면 Git 이력에는 두 파일 모두 LF로 저장되어 있다. 따라서 `pyproject.toml`은 CRLF로 변환한 뒤 비교한다.

```bash
git show 5e2bab2:README.md | sha256sum
git show 5e2bab2:pyproject.toml | sed 's/$/\r/' | sha256sum
```

결과는 다음 값과 같아야 한다. 이 두 값은 2026-10-03에 실제로 확인했다.

- `README.md`: `1085cfe89555a4efdfd8e66cfaede940efe8507f543c39b9fa76bec94b206907`
- `pyproject.toml`: `b4e5a736a7e6dc2b3383cfbf3ca8ad446a2e0f886db8a40d4ecfd0008c4f8956`

두 조건이 맞으면 원본으로 되돌린다.

```bash
git show 5e2bab2:README.md > README.md
git show 5e2bab2:pyproject.toml | sed 's/$/\r/' > pyproject.toml
```

## 2단계: 이동 파일 (MANIFEST M-001 ~ M-007), 복원 불가

이 7개 파일은 2026-10-03 사용자 요청으로 영구 삭제되었다. 원래 untracked 파일이었으므로 Git 이력에도 없고, 따라서 복원할 수 없다. 원래 내용의 SHA-256만 MANIFEST.csv의 `sha256_before`에 남아 있다.

## 3단계: .gitignore 규칙 되돌리기 (MANIFEST M-026)

`.gitignore`의 마지막 줄 `.omc/`를 제거한다. 그러면 루트 `.omc/`는 다시 untracked 상태가 되고, 로컬 sdist에 다시 포함된다.

## 4단계: 이번 작업에서 새로 만든 파일 처리

이번 작업은 다음 파일을 새로 만들었다.

- `AGENTS.md`
- `_DELETE_REVIEW/20261003-232745/README.md`: 2026-10-03 사용자 요청으로 삭제되었다.
- `docs/maintenance/repository-cleanup/20261003-232745/` 아래의 REPORT.md, MANIFEST.csv, RESTORE.md

복원 과정에서 이 파일이 불필요해져도 이 안내는 삭제를 지시하지 않는다. 예를 들어 `AGENTS.md`를 저장소 루트에서 제외하려면, 사람이 보관 위치를 정해 옮긴 뒤 MANIFEST.csv에 해당 이동을 기록해야 한다. 또한 정리 기록 3개는 복원 이력의 근거이므로 원위치에 유지한다. 영구 삭제 여부는 사람이 결정한다.

## 5단계: 복원 후 확인

```bash
uv run --no-sync python -m unittest discover -s tests
uv lock --check
git status --porcelain=v1
```

테스트는 정리 전 기준으로 136개 실행, 2개 건너뜀, 실패 0개였다.
