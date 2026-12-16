---
name: skill-created
description: finminer용 새 Claude Code 스킬을 .claude/skills/ 아래에 규칙에 맞게 만든다. "스킬 만들어줘", "이 작업을 스킬로" 요청에 사용.
---

# 스킬 생성

## 절차
1. 이름과 목적을 확인한다. 이름은 소문자와 하이픈(`kebab-case`), 폴더명과 frontmatter `name`이 같아야 한다.
2. 이미 비슷한 스킬이 있는지 `.claude/skills/`를 확인한다. 있으면 새로 만들지 말고 기존 것을 고칠지 묻는다.
3. 부작용을 판단한다. 외부에 공개되거나 되돌리기 어려운 작업(이슈·댓글 생성, 배포, push, 데이터 삭제)이면 `disable-model-invocation: true`를 넣는다.
4. `.claude/skills/<name>/SKILL.md`를 만든다.

## 템플릿
```markdown
---
name: <name>
description: <무엇을 하는지>. <언제 쓰는지: 어떤 요청이나 상황>.
---

# <제목>

## 사전 조건
- 필요한 도구, 상태

## 절차
1. ...

## 규칙
- finminer 규칙(CLAUDE.md)과 충돌하지 않게
- 사용자 확인이 필요한 지점 명시

## 출력
- 결과물 위치와 형식
```

## 마무리
- `description`만 보고 언제 쓰는지 알 수 있는지 다시 읽어본다.
- 새 스킬은 세션을 다시 시작해야 목록에 반영될 수 있다고 알린다.
