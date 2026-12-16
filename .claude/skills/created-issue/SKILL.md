---
name: created-issue
description: GitHub 이슈를 실제로 생성한다. issue-draft로 만든 초안이나 사용자가 준 내용을 liamgeni/finminer 저장소에 올릴 때 사용.
disable-model-invocation: true
---

# 이슈 생성

## 사전 조건
- `gh` CLI 설치와 로그인이 필요하다. `gh auth status`로 확인하고, 안 되어 있으면 멈추고 사용자에게 알린다.

## 절차
1. 입력을 정한다.
   - 인자로 초안 파일 경로가 오면 그 파일을 쓴다.
   - 없으면 `.claude/issue-drafts/`에서 가장 최근 초안을 보여주고 이걸로 할지 확인한다.
   - 초안이 없으면 issue-draft 형식으로 먼저 초안을 만들어 보여준다.
2. 올리기 전에 제목, 라벨, 본문 요약을 보여주고 **사용자 확인을 받는다.** 이슈 생성은 외부에 공개되는 작업이다.
3. 생성한다.
   ```bash
   gh issue create --title "<제목>" --body-file <본문 파일> --label "<라벨>"
   ```
   라벨이 저장소에 없으면 라벨 없이 만들고, 그 사실을 알린다.
4. 생성된 이슈 URL과 번호를 알려준다. 사용한 초안 파일 맨 위에 `issue: #<번호>`를 기록한다.

## 주의
- 본문에 `.env` 값, API 키, 개인정보를 넣지 않는다.
- `@이름`은 실제로 알릴 사람일 때만 쓴다.
