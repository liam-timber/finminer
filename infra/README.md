# infra

finminer GCP 인프라를 Pulumi(Python)로 관리합니다. 2026-12-18 콘솔로 만든 리소스를 `pulumi import`로 가져왔습니다 (#40).
**이후 변경은 콘솔이 아니라 이 코드로만 합니다.**

## 관리 대상

| 영역 | 리소스 |
|---|---|
| 네트워크 | VPC `finminer-vpc`, 서브넷 `finminer-seoul`(10.10.0.0/24), 방화벽 `finminer-allow-iap-ssh`(IAP SSH만), Router, Cloud NAT, 출구 고정 IP |
| 권한 | 서비스 계정 `finminer-vm` (로그 작성자, 모니터링 측정항목 작성자) |
| 서버 | VM `finminer-dev` (asia-northeast3-c, e2-standard-4, 외부 IP 없음), 부팅·데이터 디스크 각 30GB |
| 가동 일정 | 인스턴스 일정 `finminer-dev-schedule` (평일 06:00 시작, 매일 21:30 종료, Asia/Seoul), Compute Engine 서비스 에이전트에 이 VM만 시작·종료 권한 (#97) |
| 백업 | 스냅샷 일정 2개(데이터·부팅), 백업 버킷과 VM 권한(올리기·읽기만) |
| 알림 | 데이터 디스크 사용률 70% 초과 |

관리하지 않는 것:
- **VM 안의 설정** (Docker, `/mnt/data` 마운트, liam 계정, cron 백업): 절차는 #41.
- **알림 채널(이메일)**: 개인정보라 ID만 참조.
- **state 버킷** `finminer-pulumi-state`: 이 스택의 state가 들어 있어 스스로 관리하지 않음.

## 준비

```bash
brew install pulumi/tap/pulumi
gcloud auth application-default login
pulumi login gs://finminer-pulumi-state

cd infra
uv sync
pulumi stack select dev
```

- 의존성은 `pyproject.toml` + `uv.lock`(uv)으로 관리합니다. 추가는 `uv add <패키지>`, 버전 갱신은 `uv lock --upgrade-package <패키지>` 후 `uv sync`.
- Python 버전은 `.python-version`(3.14). uv가 없으면 해당 버전을 내려받습니다.
- Pulumi는 `Pulumi.yaml`의 `toolchain: uv` 설정으로 `.venv`를 사용합니다.

- 스택 설정 `Pulumi.dev.yaml`은 git에서 제외됩니다 (프로젝트 ID, 알림 채널 ID). 새 환경에서는 `Pulumi.dev.yaml.example`을 보고 `pulumi config set`으로 만듭니다.
- 아직 비밀 값을 config에 넣지 않으므로 passphrase는 비워 둡니다 (`export PULUMI_CONFIG_PASSPHRASE=""`). 비밀 값을 넣기 전에 Cloud KMS 시크릿 공급자로 바꿉니다.

## 변경 절차

1. 이슈와 브랜치를 만들고 `__main__.py`를 고칩니다.
2. `pulumi preview --diff`로 무엇이 바뀌는지 확인하고 결과를 PR에 붙입니다.
   - **replace(교체)**가 나오면 멈추고 다시 봅니다. VM·디스크 교체는 데이터 유실로 이어질 수 있습니다.
3. merge 후 `pulumi up`. (#42에서 GitHub Actions로 자동화 예정)

## 정리 기록

- 2026-12-18: 쓰지 않는 `default` 네트워크와 방화벽 규칙 4개(0.0.0.0/0 SSH·RDP 포함)를 `gcloud`로 삭제. Pulumi 관리 대상이 아니던 기본 리소스라 일회성으로 정리 (#40).

## 안전장치

- 모든 리소스 `protect=True`: 코드에서 지워도 실제 리소스는 삭제되지 않고 오류가 납니다. 삭제하려면 protect를 먼저 풉니다.
- VM `deletion_protection=True`.
- 부팅 이미지 변경은 무시(`ignore_changes`): 새 Ubuntu 이미지가 나와도 디스크·VM이 교체되지 않습니다.
