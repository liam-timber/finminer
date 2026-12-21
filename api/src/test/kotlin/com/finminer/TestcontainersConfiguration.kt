package com.finminer

import org.springframework.boot.test.context.TestConfiguration
import org.springframework.boot.testcontainers.service.connection.ServiceConnection
import org.springframework.context.annotation.Bean
import org.testcontainers.containers.GenericContainer
import org.testcontainers.postgresql.PostgreSQLContainer
import org.testcontainers.utility.DockerImageName

/**
 * 테스트용 PostgreSQL·Redis. compose.yaml과 같은 이미지를 쓴다.
 * @ServiceConnection이 컨테이너 접속 정보를 DataSource·Redis 연결에 넣으므로 별도 URL 설정이 필요 없다.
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

	@Bean
	@ServiceConnection(name = "redis")
	fun redisContainer(): GenericContainer<*> =
		GenericContainer(DockerImageName.parse("redis:8.12"))
			.withExposedPorts(6379)
}
