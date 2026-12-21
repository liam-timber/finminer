package com.finminer

import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.context.annotation.Import
import org.springframework.data.redis.core.StringRedisTemplate
import org.springframework.jdbc.core.JdbcTemplate
import java.time.Duration
import kotlin.test.assertEquals

@SpringBootTest
@Import(TestcontainersConfiguration::class)
class FinminerApplicationTests {

	@Autowired
	lateinit var jdbcTemplate: JdbcTemplate

	@Autowired
	lateinit var redisTemplate: StringRedisTemplate

	/** 컨텍스트가 뜨면 Flyway 적용, Hibernate validate, Redis 연결 설정이 통과한 것이다. */
	@Test
	fun contextLoads() {
	}

	@Test
	fun `Flyway V1이 적용되어 기준 테이블이 모두 있다`() {
		val tables = jdbcTemplate.queryForList(
			"""
			select table_name from information_schema.tables
			where table_schema = 'public' and table_name <> 'flyway_schema_history'
			""".trimIndent(),
			String::class.java,
		)
		assertEquals(15, tables.size, "V1 테이블 수: $tables")
	}

	@Test
	fun `Redis에 쓰고 읽을 수 있다`() {
		redisTemplate.opsForValue().set("test:ping", "pong", Duration.ofSeconds(30))
		assertEquals("pong", redisTemplate.opsForValue().get("test:ping"))
	}
}
