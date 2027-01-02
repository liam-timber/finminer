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

/** 지수보다 강한 종목 (#199). 실제 PostgreSQL 17 (Testcontainers). */
@SpringBootTest
@AutoConfigureMockMvc
@Import(TestcontainersConfiguration::class)
@TestPropertySource(properties = ["REDIS_HOST=localhost", "REDIS_PORT=6379", "REDIS_PASSWORD="])
class ScreenApiTests {

    @Autowired lateinit var mvc: MockMvcTester
    @Autowired lateinit var jdbc: JdbcTemplate

    private val prev = "2026-12-29"
    private val day = "2026-12-30"

    @BeforeEach
    fun seed() {
        // 코스피 −1.16% (5238.44 → 5177.80), 코스닥 +2.27% (761.80 → 779.11): 실측 2026-12-30
        val kospi = index("001", "종합", "KOSPI")
        val kosdaq = index("301", "코스닥 종합", "KOSDAQ")
        indexDay(kospi, prev, "5238.44"); indexDay(kospi, day, "5177.80")
        indexDay(kosdaq, prev, "761.80"); indexDay(kosdaq, day, "779.11")

        // 코스피 종목
        stock("011390", "부산산업", "KOSPI", "COMMON", prevClose = 10000, close = 11853, valueMil = 50_000)   // +18.53%
        stock("207940", "삼성바이오로직스", "KOSPI", "COMMON", prevClose = 1000000, close = 1084000, valueMil = 900_000) // +8.40%
        stock("005935", "삼성전자우", "KOSPI", "PREFERRED", prevClose = 50000, close = 51000, valueMil = 100_000) // +2%
        stock("005930", "삼성전자", "KOSPI", "COMMON", prevClose = 60000, close = 59000, valueMil = 2_000_000)  // 내림 → 제외
        stock("000010", "작은종목", "KOSPI", "COMMON", prevClose = 1000, close = 1100, valueMil = 50)          // +10%, 거래대금 5천만 원
        stock("000020", "거래정지", "KOSPI", "COMMON", prevClose = 1000, close = 1200, valueMil = 0, volume = 0)
        // 분할: 원주가는 1/50로 떨어졌지만 수정주가로는 +3%
        stock("000030", "분할종목", "KOSPI", "COMMON", prevClose = 100000, close = 2060, valueMil = 10_000,
              prevAdjClose = "2000", adjClose = "2060")
        // 코스닥 종목: 지수가 올라 대상 아님
        stock("000040", "코스닥종목", "KOSDAQ", "COMMON", prevClose = 1000, close = 1300, valueMil = 10_000)
        // 지금은 코스피지만 그날 금융위 시세에는 코스닥 → 코스닥 지수와 비교 → 대상 아님
        stock("000050", "이전종목", "KOSPI", "COMMON", prevClose = 1000, close = 1500, valueMil = 10_000)
        jdbc.update("""INSERT INTO daily_price_fsc (isin, trade_date, stock_code, name, market, close_price, source)
                       VALUES ('KR7000050003', CAST(? AS date), '000050', '이전종목', 'KOSDAQ', 1500, 'DATA_GO_KR')""", day)
    }

    @AfterEach
    fun clean() {
        jdbc.execute("TRUNCATE index_daily, market_index, daily_price_adjusted, daily_price, daily_price_fsc, stock, company RESTART IDENTITY CASCADE")
    }

    private fun index(code: String, name: String, market: String): Int = jdbc.queryForObject(
        "INSERT INTO market_index (code, name, market, source) VALUES (?, ?, ?, 'LS') RETURNING id", Int::class.java, code, name, market)!!

    private fun indexDay(id: Int, date: String, close: String) {
        jdbc.update("INSERT INTO index_daily (index_id, trade_date, close_value, source) VALUES (?, CAST(? AS date), CAST(? AS numeric), 'LS')",
            id, date, close)
    }

    private fun stock(code: String, name: String, market: String, type: String, prevClose: Int, close: Int, valueMil: Long,
                      volume: Long = 1000, prevAdjClose: String = prevClose.toString(), adjClose: String = close.toString()) {
        val id = jdbc.queryForObject(
            "INSERT INTO stock (stock_code, isin, name, market, stock_type, source) VALUES (?, ?, ?, ?, ?, 'LS') RETURNING id",
            Int::class.java, code, "KR7${code}003", name, market, type)!!
        for ((date, c, adj) in listOf(Triple(prev, prevClose, prevAdjClose), Triple(day, close, adjClose))) {
            jdbc.update("""INSERT INTO daily_price (stock_id, trade_date, close_price, volume, trading_value_mil, source)
                           VALUES (?, CAST(? AS date), ?, ?, ?, 'LS')""", id, date, c, volume, valueMil)
            jdbc.update("""INSERT INTO daily_price_adjusted (stock_id, trade_date, adjust_factor, adj_close, total_return_index)
                           VALUES (?, CAST(? AS date), 1, CAST(? AS numeric), 1)""", id, date, adj)
        }
    }

    private fun codes(url: String): List<String> {
        val result = mvc.get().uri(url).exchange()
        assertThat(result).hasStatus(HttpStatus.OK)
        return Regex(""""code":"(\d{6})"""").findAll(result.response.contentAsString).map { it.groupValues[1] }.toList()
    }

    @Test
    fun `지수가 내린 시장에서 오른 종목을 초과 등락률 순으로`() {
        val result = mvc.get().uri("/api/screens/outperform?date=$day").exchange()
        assertThat(result).hasStatus(HttpStatus.OK)
        assertThat(result).bodyJson().extractingPath("$.previousDate").isEqualTo(prev)
        assertThat(result).bodyJson().extractingPath("$.indexes[0].market").isEqualTo("KOSDAQ")
        assertThat(result).bodyJson().extractingPath("$.indexes[1].changeRate").isEqualTo(-0.011576)
        // 부산산업 +18.53% → 작은종목 +10% → 삼성바이오 +8.4% → 분할종목 +3%(수정주가) → 삼성전자우 +2%
        assertThat(codes("/api/screens/outperform?date=$day")).containsExactly("011390", "000010", "207940", "000030", "005935")
        assertThat(result).bodyJson().extractingPath("$.stocks[0].changeRate").isEqualTo(0.1853)
        assertThat(result).bodyJson().extractingPath("$.stocks[0].excessRate").isEqualTo(0.196876)
        assertThat(result).bodyJson().extractingPath("$.stocks[0].tradingValue").isEqualTo(50_000_000_000)
    }

    @Test
    fun `거래대금·우선주·개수 조건`() {
        assertThat(codes("/api/screens/outperform?date=$day&minTradingValue=1000000000&excludePreferred=true&limit=2"))
            .containsExactly("011390", "207940")
    }

    @Test
    fun `지수가 오른 시장만 고르면 빈 목록, 기본 날짜는 최근 거래일`() {
        assertThat(codes("/api/screens/outperform?market=KOSDAQ")).isEmpty()
        val latest = mvc.get().uri("/api/screens/outperform").exchange()
        assertThat(latest).bodyJson().extractingPath("$.date").isEqualTo(day)
    }

    @Test
    fun `지수 자료가 없는 날은 404`() {
        assertThat(mvc.get().uri("/api/screens/outperform?date=2026-12-31").exchange()).hasStatus(HttpStatus.NOT_FOUND)
    }
}
