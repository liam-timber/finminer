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
import java.math.BigDecimal

/** 배당 이력·배당 일정 API (#147). 실제 PostgreSQL 17 (Testcontainers), Flyway V1~V6. */
@SpringBootTest
@AutoConfigureMockMvc
@Import(TestcontainersConfiguration::class)
@TestPropertySource(properties = ["REDIS_HOST=localhost", "REDIS_PORT=6379", "REDIS_PASSWORD="])
class DividendApiTests {

    @Autowired lateinit var mvc: MockMvcTester
    @Autowired lateinit var jdbc: JdbcTemplate

    private var samsung = 0
    private var celltrion = 0

    @BeforeEach
    fun seed() {
        samsung = stock("005930", "KR7005930003", "삼성전자")
        celltrion = stock("068270", "KR7068270008", "셀트리온")
        // 삼성전자 2024 사업연도: 분기 3번 + 결산
        dividend(samsung, "2024-03-31", "2024-03-28", "QUARTERLY", "CASH", 2024, "361")
        dividend(samsung, "2024-06-30", "2024-06-27", "INTERIM", "CASH", 2024, "361")
        dividend(samsung, "2024-09-30", "2024-09-27", "QUARTERLY", "CASH", 2024, "361")
        dividend(samsung, "2024-12-31", "2024-12-27", "ANNUAL", "CASH", 2024, "363")
        dividend(samsung, "2025-03-31", "2025-03-28", "QUARTERLY", "CASH", 2025, "365")
        // 셀트리온 2024 결산: 현금 750원 + 주식 0.05주 (같은 날)
        dividend(celltrion, "2024-12-31", "2024-12-27", "ANNUAL", "STOCK", 2024, "0.05")
        dividend(celltrion, "2024-12-31", "2024-12-27", "ANNUAL", "CASH", 2024, "750")
    }

    @AfterEach
    fun clean() {
        jdbc.execute("TRUNCATE dividend, stock, company RESTART IDENTITY CASCADE")
    }

    private fun stock(code: String, isin: String, name: String): Int = jdbc.queryForObject(
        """INSERT INTO stock (stock_code, isin, name, market, stock_type, source)
           VALUES (?, ?, ?, 'KOSPI', 'COMMON', 'LS') RETURNING id""",
        Int::class.java, code, isin, name,
    )!!

    private fun dividend(stockId: Int, record: String, ex: String, kind: String, type: String, year: Int, perShare: String) =
        jdbc.update(
            """INSERT INTO dividend (stock_id, fiscal_year, dividend_kind, dividend_type, record_date, ex_dividend_date,
                                     dividend_per_share, source)
               VALUES (?, ?, ?, ?, CAST(? AS date), CAST(? AS date), ?, 'DATA_GO_KR')""",
            stockId, year, kind, type, record, ex, BigDecimal(perShare),
        )

    @Test
    fun `종목 배당 이력은 기준일 순, 연도별 합계는 현금과 주식을 따로`() {
        val samsungResult = mvc.get().uri("/api/stocks/005930/dividends").exchange()
        assertThat(samsungResult).hasStatusOk()
        val json = assertThat(samsungResult).bodyJson()
        json.extractingPath("$.code").isEqualTo("005930")
        json.extractingPath("$.items[*].recordDate")
            .isEqualTo(listOf("2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31", "2025-03-31"))
        json.extractingPath("$.items[3].exDividendDate").isEqualTo("2024-12-27")
        json.extractingPath("$.items[3].perShare").isEqualTo(363)            // 363.000000 → 363
        json.extractingPath("$.items[3].unit").isEqualTo("KRW")
        json.extractingPath("$.yearly[0].fiscalYear").isEqualTo(2024)
        json.extractingPath("$.yearly[0].cashPerShare").isEqualTo(1446)      // 361 × 3 + 363
        json.extractingPath("$.yearly[0].cashCount").isEqualTo(4)
        json.extractingPath("$.yearly[0].stockPerShare").isNull()

        val cell = assertThat(mvc.get().uri("/api/stocks/068270/dividends").exchange()).bodyJson()
        cell.extractingPath("$.items[*].type").isEqualTo(listOf("CASH", "STOCK"))   // 같은 날은 현금 → 주식
        cell.extractingPath("$.items[1].perShare").isEqualTo(0.05)
        cell.extractingPath("$.items[1].unit").isEqualTo("SHARES")
        cell.extractingPath("$.yearly[0].cashPerShare").isEqualTo(750)
        cell.extractingPath("$.yearly[0].stockPerShare").isEqualTo(0.05)
    }

    @Test
    fun `배당 이력 기간 지정, 없는 종목 404, 거꾸로 된 기간 400`() {
        val json = assertThat(mvc.get().uri("/api/stocks/005930/dividends?from=2024-06-01&to=2024-12-31").exchange())
            .bodyJson()
        json.extractingPath("$.items[*].recordDate").isEqualTo(listOf("2024-06-30", "2024-09-30", "2024-12-31"))
        assertThat(mvc.get().uri("/api/stocks/999999/dividends").exchange()).hasStatus(HttpStatus.NOT_FOUND)
        assertThat(mvc.get().uri("/api/stocks/005930/dividends?from=2025-01-01&to=2024-01-01").exchange())
            .hasStatus(HttpStatus.BAD_REQUEST)
    }

    @Test
    fun `배당 일정은 배당락일 기준 전 종목, 종목명 포함`() {
        val json = assertThat(mvc.get().uri("/api/market/dividends?from=2024-12-27&to=2024-12-27").exchange()).bodyJson()
        json.extractingPath("$.items[*].code").isEqualTo(listOf("005930", "068270", "068270"))
        json.extractingPath("$.items[0].name").isEqualTo("삼성전자")
        json.extractingPath("$.items[0].recordDate").isEqualTo("2024-12-31")
        json.extractingPath("$.items[2].type").isEqualTo("STOCK")
        json.extractingPath("$.items[2].market").isEqualTo("KOSPI")
    }

    @Test
    fun `배당 일정 기간 검사`() {
        assertThat(mvc.get().uri("/api/market/dividends?from=2025-01-01&to=2024-12-01").exchange())
            .hasStatus(HttpStatus.BAD_REQUEST)
        assertThat(mvc.get().uri("/api/market/dividends?from=2024-01-01&to=2024-12-31").exchange())
            .hasStatus(HttpStatus.BAD_REQUEST)                                 // 92일 초과
        val json = assertThat(mvc.get().uri("/api/market/dividends?from=2030-01-01").exchange()).bodyJson()
        json.extractingPath("$.to").isEqualTo("2030-01-31")                    // 기본 30일
        json.extractingPath("$.items").asArray().isEmpty()
    }
}
