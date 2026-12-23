# finminer API 이미지 (#109)
# - JDK는 Amazon Corretto 21.0.13 이상 (CLAUDE.md 보안 패치 요구사항). 빌드는 JDK, 실행은 headless
# - non-root(uid 10001)로 실행. 비밀 값은 이미지에 넣지 않고 compose가 .env를 환경 변수로 넘긴다
# - 서버에서는 prod 프로필: DB 접속은 .env, Flyway 끔(스키마는 scripts/deploy.sh의 flyway), 읽기 전용 계정
FROM amazoncorretto:21.0.13-al2023 AS build
# gradlew가 xargs를 쓰는데 AL2023 기본 이미지에는 없다 (빌드 단계에만 설치, 실행 이미지에는 없음)
RUN dnf install -y -q findutils && dnf clean all
WORKDIR /src
# 의존성 먼저 (코드만 바뀌면 이 층은 캐시)
COPY gradlew settings.gradle.kts build.gradle.kts ./
COPY gradle ./gradle
RUN ./gradlew --no-daemon -q dependencies > /dev/null
COPY src ./src
RUN ./gradlew --no-daemon -q bootJar -x test && cp build/libs/*.jar /src/app.jar

FROM amazoncorretto:21.0.13-al2023-headless
WORKDIR /app
COPY --from=build /src/app.jar /app/app.jar
ENV TZ=Asia/Seoul \
    SPRING_PROFILES_ACTIVE=prod \
    JAVA_TOOL_OPTIONS="-XX:MaxRAMPercentage=75 -XX:+ExitOnOutOfMemoryError -Djava.io.tmpdir=/tmp"
USER 10001
EXPOSE 8080
ENTRYPOINT ["java", "-jar", "/app/app.jar"]
