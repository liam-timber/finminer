package com.finminer

import org.springframework.boot.test.context.TestConfiguration
import org.springframework.boot.testcontainers.service.connection.ServiceConnection
import org.springframework.context.annotation.Bean
import org.testcontainers.postgresql.PostgreSQLContainer
import org.testcontainers.utility.DockerImageName

/**
 * 테스트용 PostgreSQL. compose.yaml과 같은 이미지(postgres:17)를 쓴다.
 * @ServiceConnection이 컨테이너 접속 정보를 DataSource에 연결하므로 별도 URL 설정이 필요 없다.
 * 컨테이너는 테스트 컨텍스트 하나당 한 번 뜨고, 같은 설정의 테스트끼리 재사용된다.
 */
@TestConfiguration(proxyBeanMethods = false)
class TestcontainersConfiguration {

	@Bean
	@ServiceConnection
	fun postgresContainer(): PostgreSQLContainer =
		PostgreSQLContainer(DockerImageName.parse("postgres:17"))
			.withEnv("TZ", "Asia/Seoul")
			.withEnv("PGTZ", "Asia/Seoul")
}
