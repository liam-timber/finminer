---
name: harness-audit
description: Claude Code 하네스(CLAUDE.md, .claude/settings.json, 훅, 스킬, 에이전트)가 서로 맞고 제대로 동작하는지 점검한다. 설정을 바꾼 뒤나 "하네스 점검" 요청에 사용. 수정은 확인 후에만.
---

# 하네스 점검

## 점검 항목
1. **settings.json**
   - JSON 문법이 맞는지 (`python3 -m json.tool .claude/settings.json`)
   - **훅이 가리키는 스크립트가 실제로 있는지, 실행되는지** (없으면 모든 해당 도구가 막힌다)
   - `deny` 규칙이 의도보다 넓지 않은지 (예: `Read(./.env.*)`가 `.env.example`까지 막는 경우)
   - `allow` 규칙에 위험한 명령이 없는지
2. **훅 동작 테스트:** 샘플 JSON을 stdin으로 넣어 허용·차단이 기대대로인지 확인한다.
3. **스킬**
   - 각 폴더에 `SKILL.md`가 있고 frontmatter의 `name`이 폴더명과 같은지
   - `description`이 언제 쓰는지 분명한지
   - 외부에 영향을 주는 스킬(이슈 생성, 댓글, 배포)에 `disable-model-invocation: true`가 있는지
   - 필요한 도구(`gh`, `node` 등)가 설치되어 있는지
4. **에이전트:** `.claude/agents/*.md`의 frontmatter(name, description, tools)가 유효한지
5. **CLAUDE.md**
   - README·ERD·실제 코드와 어긋나는 규칙이 없는지
   - 규칙 중 훅이나 테스트로 강제할 수 있는 것이 있는지 (하네스 개선 제안)

## 보고 형식
| 항목 | 상태 (정상/문제/개선) | 내용 | 제안 |
|---|---|---|---|

수정은 보고 후 사용자 확인을 받고 한다.
