package com.finminer

import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.context.annotation.Import
import org.springframework.data.redis.core.StringRedisTemplate
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.test.context.TestPropertySource
import java.time.Duration
import kotlin.test.assertEquals

@SpringBootTest
@Import(TestcontainersConfiguration::class)
// .env가 없는 CI에서도 설정 자리표시자가 풀리게 한다. 실제 접속은 Testcontainers(@ServiceConnection)가 덮어쓴다
@TestPropertySource(properties = ["REDIS_HOST=localhost", "REDIS_PORT=6379", "REDIS_PASSWORD="])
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
	fun `Flyway 마이그레이션이 적용되어 테이블이 모두 있다`() {
		val tables = jdbcTemplate.queryForList(
			"""
			select table_name from information_schema.tables
			where table_schema = 'public' and table_name <> 'flyway_schema_history'
			""".trimIndent(),
			String::class.java,
		)
		// V1 15개 + V2 daily_investor_flow (V3·V5·V6·V9·V10은 컬럼·제약 변경만) + V4 price_adjustment_event + V7 public_holiday
		// + V8 daily_price_adjusted·price_adjusted_state + V11 daily_price_fsc + V12 market_index·index_daily
		assertEquals(23, tables.size, "테이블 수: $tables")
	}

	@Test
	fun `Redis에 쓰고 읽을 수 있다`() {
		redisTemplate.opsForValue().set("test:ping", "pong", Duration.ofSeconds(30))
		assertEquals("pong", redisTemplate.opsForValue().get("test:ping"))
	}
}
