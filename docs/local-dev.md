# 로컬 개발: API 띄우기

프론트(`finminer-web`)는 로컬 API(`http://localhost:8080`)를 부른다. 명세는 `http://localhost:8080/v3/api-docs`, 문서 화면은 `/swagger-ui.html`.

## 1) 로컬 DB로 (기본)

```bash
cd api && ./gradlew bootRun
```
- `compose.yaml`의 postgres·redis를 자동으로 띄우고 Flyway로 스키마를 맞춘다
- 로컬 DB에는 수집 데이터가 없다 (수집은 서버에서만, #41). 검색 결과가 비어 있는 게 정상

## 2) 서버 DB로 (실제 데이터)

서버 DB를 IAP 터널로 로컬 포트에 연결하고, `serverdb` 프로필로 띄운다.

1. **읽기 전용 계정** (서버에서 한 번만): `finminer_ro`. 만드는 SQL은 아래 "읽기 전용 계정"
2. **로컬 `.env`에 추가** (값은 비밀번호 관리자에서)
   ```
   SERVER_DB_PORT=15432
   SERVER_DB_NAME=<서버 .env의 POSTGRES_DB>
   SERVER_DB_USER=finminer_ro
   SERVER_DB_PASSWORD=<finminer_ro 비밀번호>
   ```
3. **터널** (창을 켜 둔다): `fmdb` (`~/.zshrc` 함수) 또는
   ```bash
   gcloud compute ssh finminer-dev --zone asia-northeast3-c --tunnel-through-iap -- -L 15432:localhost:5432 -N
   ```
4. **API**
   ```bash
   cd api && ./gradlew bootRun --args='--spring.profiles.active=serverdb'
   ```

`serverdb` 프로필(`application-serverdb.properties`)이 하는 일:
| 설정 | 이유 |
|---|---|
| Flyway 끔 | 로컬 앱이 서버 스키마를 바꾸지 않게. 서버 마이그레이션은 서버에서 `scripts/deploy.sh`로만 |
| 연결 읽기 전용 | 실수로 쓰지 않게 (읽기 전용 계정과 이중으로) |
| docker compose 끔 | 로컬 postgres로 자동 연결되지 않게 |

- VM은 평일 06:00~23:00에만 켜져 있다 (#97, #138). 그 밖의 시간에는 VM을 켜야 터널이 열린다
- Redis는 로컬 것을 쓴다 (`.env`의 `REDIS_*`). API 조회에는 Redis가 필요 없어 꺼져 있어도 API는 동작한다 (health에서만 DOWN)

## 읽기 전용 계정 (서버에서 한 번)

서버 `liam` 계정, `~/dev/finminer`에서. 비밀번호는 `openssl rand -base64 24`로 만들어 비밀번호 관리자에 보관.

```bash
docker compose exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v db="$POSTGRES_DB" -v owner="$POSTGRES_USER"' <<'SQL'
CREATE ROLE finminer_ro LOGIN PASSWORD '여기에_비밀번호';
GRANT CONNECT ON DATABASE :"db" TO finminer_ro;
GRANT USAGE ON SCHEMA public TO finminer_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO finminer_ro;
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public GRANT SELECT ON TABLES TO finminer_ro;
SQL
history -c
```
`ALTER DEFAULT PRIVILEGES` 덕분에 V4 이후 새 테이블에도 조회 권한이 자동으로 붙는다. 정식 계정 분리는 #72.
