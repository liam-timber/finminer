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

/** 배당 이력·배당 일정 API (#147), 예상 배당 (#151). 실제 PostgreSQL 17 (Testcontainers), Flyway V1~V6. */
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
        jdbc.execute("TRUNCATE daily_price_adjusted, dividend, trading_calendar, stock, company RESTART IDENTITY CASCADE")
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

    // ── 수정 배당금 (#174) ───────────────────────────────

    private fun factor(stockId: Int, date: String, factor: String) = jdbc.update(
        """INSERT INTO daily_price_adjusted (stock_id, trade_date, adjust_factor, adj_close, total_return_index)
           VALUES (?, CAST(? AS date), ?, 1, 1)""",
        stockId, date, BigDecimal(factor),
    )

    @Test
    fun `수정 배당금은 배당락일의 수정 계수를 곱한 지금 주식 기준 금액`() {
        dividend(samsung, "2004-12-31", "2004-12-29", "ANNUAL", "CASH", 2004, "5000")   // 2018년 50:1 분할 전
        factor(samsung, "2004-12-30", "0.02")          // 배당락일(12/29)에 거래 행이 없으면 다음 거래일의 계수
        listOf("2024-03-28", "2024-06-27", "2024-09-27", "2024-12-27").forEach { factor(samsung, it, "1") }
        factor(celltrion, "2024-12-27", "1")
        // 2025-03-28(삼성 2025 1분기 배당락)은 아직 계산 전 → null

        val json = assertThat(mvc.get().uri("/api/stocks/005930/dividends").exchange()).bodyJson()
        json.extractingPath("$.items[0].recordDate").isEqualTo("2004-12-31")
        json.extractingPath("$.items[0].perShare").isEqualTo(5000)             // 원본은 그대로
        json.extractingPath("$.items[0].adjustedPerShare").isEqualTo(100)      // 5,000 × 0.02
        json.extractingPath("$.items[4].adjustedPerShare").isEqualTo(363)
        json.extractingPath("$.items[5].adjustedPerShare").isNull()            // 계수 없음
        json.extractingPath("$.yearly[0].adjustedCashPerShare").isEqualTo(100)
        json.extractingPath("$.yearly[1].adjustedCashPerShare").isEqualTo(1446)
        json.extractingPath("$.yearly[2].adjustedCashPerShare").isNull()       // 2025: 계수 없는 배당이 있음

        val cell = assertThat(mvc.get().uri("/api/stocks/068270/dividends").exchange()).bodyJson()
        cell.extractingPath("$.items[0].adjustedPerShare").isEqualTo(750)
        cell.extractingPath("$.items[1].adjustedPerShare").isNull()            // 주식배당은 비율이라 없음
    }

    // ── 예상 배당 (#151) ─────────────────────────────────

    /** 2026-12-01 ~ 2027-01-15 평일을 거래일로, 12/31 연말 휴장·1/1 신정은 휴장 */
    private fun seedCalendar() {
        var d = java.time.LocalDate.of(2026, 12, 1)
        while (!d.isAfter(java.time.LocalDate.of(2027, 1, 15))) {
            val open = d.dayOfWeek.value < 6 && !(d.monthValue == 12 && d.dayOfMonth == 31) && !(d.monthValue == 1 && d.dayOfMonth == 1)
            jdbc.update("INSERT INTO trading_calendar (trade_date, is_open, note) VALUES (?, ?, ?)", d, open, if (open) "예상" else "예상·휴장")
            d = d.plusDays(1)
        }
    }

    private fun annualThreeYears(stockId: Int, amounts: List<String>) {
        listOf(2023, 2024, 2025).zip(amounts).forEach { (y, a) ->
            dividend(stockId, "$y-12-31", "$y-12-27", "ANNUAL", "CASH", y, a)
        }
    }

    @Test
    fun `3년 연속 12월 말 결산배당이면 올해를 예상으로, 금액은 비우고 작년 금액을 참고로`() {
        seedCalendar()
        val oci = stock("010060", "KR7010060002", "OCI홀딩스")
        annualThreeYears(oci, listOf("3200", "3200", "3500"))
        val json = assertThat(mvc.get().uri("/api/market/dividends?from=2026-12-28&to=2027-01-10").exchange()).bodyJson()
        json.extractingPath("$.items[*].code").isEqualTo(listOf("010060"))
        json.extractingPath("$.items[0].status").isEqualTo("EXPECTED")
        json.extractingPath("$.items[0].recordDate").isEqualTo("2026-12-31")
        json.extractingPath("$.items[0].exDividendDate").isEqualTo("2026-12-29")   // 12/31 연말 휴장 → 12/30 결제 → 12/29
        json.extractingPath("$.items[0].perShare").isNull()
        json.extractingPath("$.items[0].previousPerShare").isEqualTo(3500)
        json.extractingPath("$.items[0].basis").isEqualTo("최근 3년 연속 12월 말 결산배당")
    }

    @Test
    fun `기준일을 옮긴 회사, 이미 확정된 배당, 2년만 준 회사는 예상하지 않는다`() {
        seedCalendar()
        val moved = stock("000001", "KR7000001009", "기준일옮김")
        annualThreeYears(moved, listOf("100", "100", "100"))
        dividend(moved, "2026-02-20", "2026-02-19", "ANNUAL", "CASH", 2025, "100")   // 2023년 이후 월말 아닌 결산배당
        val done = stock("000002", "KR7000002007", "이미확정")
        annualThreeYears(done, listOf("200", "200", "200"))
        dividend(done, "2026-12-31", "2026-12-29", "ANNUAL", "CASH", 2026, "250")
        val short = stock("000003", "KR7000003005", "2년만")
        dividend(short, "2024-12-31", "2024-12-27", "ANNUAL", "CASH", 2024, "50")
        dividend(short, "2025-12-31", "2025-12-29", "ANNUAL", "CASH", 2025, "50")

        val json = assertThat(mvc.get().uri("/api/market/dividends?from=2026-12-28&to=2027-01-10").exchange()).bodyJson()
        json.extractingPath("$.items[*].code").isEqualTo(listOf("000002"))
        json.extractingPath("$.items[0].status").isEqualTo("CONFIRMED")
        json.extractingPath("$.items[0].perShare").isEqualTo(250)
    }

    @Test
    fun `status로 확정만 또는 예상만, 둘 다면 확정을 먼저`() {
        seedCalendar()
        val early = stock("000001", "KR7000001009", "코드가앞선예상")      // 종목코드가 더 앞서도 예상은 뒤로 (#153)
        annualThreeYears(early, listOf("10", "10", "10"))
        val oci = stock("010060", "KR7010060002", "OCI홀딩스")
        annualThreeYears(oci, listOf("3200", "3200", "3500"))
        val done = stock("000002", "KR7000002007", "이미확정")
        dividend(done, "2026-12-31", "2026-12-29", "ANNUAL", "CASH", 2026, "250")
        val uri = "/api/market/dividends?from=2026-12-28&to=2027-01-10&status="
        assertThat(mvc.get().uri(uri + "CONFIRMED").exchange()).bodyJson()
            .extractingPath("$.items[*].code").isEqualTo(listOf("000002"))
        assertThat(mvc.get().uri(uri + "EXPECTED").exchange()).bodyJson()
            .extractingPath("$.items[*].code").isEqualTo(listOf("000001", "010060"))
        val all = assertThat(mvc.get().uri("/api/market/dividends?from=2026-12-28&to=2027-01-10").exchange()).bodyJson()
        all.extractingPath("$.items[*].code").isEqualTo(listOf("000002", "000001", "010060"))   // 확정 → 예상(코드 순)
        all.extractingPath("$.items[*].status").isEqualTo(listOf("CONFIRMED", "EXPECTED", "EXPECTED"))
    }
}
