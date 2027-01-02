package com.finminer.stock

import com.finminer.TestcontainersConfiguration
import org.assertj.core.api.Assertions.assertThat
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc
import org.springframework.context.annotation.Import
import org.springframework.http.HttpStatus
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.test.context.TestPropertySource
import org.springframework.test.web.servlet.assertj.MockMvcTester

/** 지수 목록·일봉 (#201). 실제 PostgreSQL 17 (Testcontainers). */
@SpringBootTest
@AutoConfigureMockMvc
@Import(TestcontainersConfiguration::class)
@TestPropertySource(properties = ["REDIS_HOST=localhost", "REDIS_PORT=6379", "REDIS_PASSWORD="])
class MarketIndexApiTests {

    @Autowired lateinit var mvc: MockMvcTester
    @Autowired lateinit var jdbc: JdbcTemplate

    @BeforeEach
    fun seed() {
        val kospi = jdbc.queryForObject(
            "INSERT INTO market_index (code, name, market, source) VALUES ('001', '종합', 'KOSPI', 'LS') RETURNING id", Int::class.java)!!
        jdbc.update("INSERT INTO market_index (code, name, market, source) VALUES ('301', '코스닥 종합', 'KOSDAQ', 'LS')")
        jdbc.update("INSERT INTO market_index (code, name, source) VALUES ('013', '전기전자', 'LS')")   // 업종 지수는 목록에 없음
        for ((date, close) in listOf("2025-12-30" to "4100.00", "2026-12-28" to "5139.09", "2026-12-29" to "5238.44", "2026-12-30" to "5177.80")) {
            jdbc.update("""INSERT INTO index_daily (index_id, trade_date, open_value, high_value, low_value, close_value, volume_k, trading_value_mil, source)
                           VALUES (?, CAST(? AS date), CAST(? AS numeric), CAST(? AS numeric), CAST(? AS numeric), CAST(? AS numeric), 200860, 13896603, 'LS')""",
                kospi, date, close, close, close, close)
        }
    }

    @AfterEach
    fun clean() {
        jdbc.execute("TRUNCATE index_daily, market_index RESTART IDENTITY CASCADE")
    }

    @Test
    fun `지수 목록은 시장 대표 지수만, 일봉 기간과 함께`() {
        val result = mvc.get().uri("/api/indexes").exchange()
        assertThat(result).hasStatus(HttpStatus.OK)
        assertThat(result).bodyJson().extractingPath("$.items.length()").isEqualTo(2)
        assertThat(result).bodyJson().extractingPath("$.items[0].market").isEqualTo("KOSPI")
        assertThat(result).bodyJson().extractingPath("$.items[0].name").isEqualTo("코스피")
        assertThat(result).bodyJson().extractingPath("$.items[0].sourceName").isEqualTo("종합")
        assertThat(result).bodyJson().extractingPath("$.items[0].firstDate").isEqualTo("2025-12-30")
        assertThat(result).bodyJson().extractingPath("$.items[1].lastDate").isNull()
    }

    @Test
    fun `일봉 기본은 최근 거래일까지 1년, 날짜 오름차순`() {
        val result = mvc.get().uri("/api/indexes/KOSPI/daily").exchange()
        assertThat(result).hasStatus(HttpStatus.OK)
        assertThat(result).bodyJson().extractingPath("$.code").isEqualTo("001")
        assertThat(result).bodyJson().extractingPath("$.bars.length()").isEqualTo(4)   // 2025-12-30 ~ 2026-12-30
        assertThat(result).bodyJson().extractingPath("$.bars[0].time").isEqualTo("2025-12-30")
        assertThat(result).bodyJson().extractingPath("$.bars[3].close").isEqualTo(5177.80)
        assertThat(result).bodyJson().extractingPath("$.bars[3].tradingValueMil").isEqualTo(13896603)
        val ranged = mvc.get().uri("/api/indexes/KOSPI/daily?from=2026-12-29&to=2026-12-30").exchange()
        assertThat(ranged).bodyJson().extractingPath("$.bars.length()").isEqualTo(2)
    }

    @Test
    fun `자료 없는 지수는 빈 목록, 잘못된 요청은 400`() {
        assertThat(mvc.get().uri("/api/indexes/KOSDAQ/daily").exchange()).bodyJson().extractingPath("$.bars.length()").isEqualTo(0)
        assertThat(mvc.get().uri("/api/indexes/KOSPI/daily?from=2026-12-30&to=2026-12-01").exchange()).hasStatus(HttpStatus.BAD_REQUEST)
        assertThat(mvc.get().uri("/api/indexes/NASDAQ/daily").exchange()).hasStatus(HttpStatus.BAD_REQUEST)
    }
}
