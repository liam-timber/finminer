package com.finminer.ranking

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
import java.time.LocalDate

/** 투자자 순매수 순위 (#107). 실제 PostgreSQL 17 (Testcontainers). */
@SpringBootTest
@AutoConfigureMockMvc
@Import(TestcontainersConfiguration::class)
@TestPropertySource(properties = ["REDIS_HOST=localhost", "REDIS_PORT=6379", "REDIS_PASSWORD="])
class InvestorFlowRankingTests {

    @Autowired lateinit var mvc: MockMvcTester
    @Autowired lateinit var jdbc: JdbcTemplate

    private val day = LocalDate.of(2026, 12, 22)
    private val prev = LocalDate.of(2026, 12, 19)

    private val flowColumns = listOf(
        "private_equity", "financial_investment", "insurance", "investment_trust", "bank", "other_financial",
        "pension_fund", "other_corporation", "individual", "registered_foreign", "unregistered_foreign", "state",
        "institution_total", "foreign_total", "other_total",
    )

    /** close: 종가(= 단가로도 씀), net: 투자자별 순매수량, volume: 그날 거래량 */
    private fun stock(code: String, name: String, market: String, close: Int, prevClose: Int?, volume: Long,
                      net: Map<String, Long>, price: Map<String, Int> = emptyMap()) {
        val id = jdbc.queryForObject(
            "INSERT INTO stock (stock_code, isin, name, market, stock_type, source) VALUES (?, ?, ?, ?, 'COMMON', 'LS') RETURNING id",
            Int::class.java, code, "KR7${code}000", name, market,
        )!!
        jdbc.update(
            "INSERT INTO daily_price (stock_id, trade_date, close_price, volume, source) VALUES (?, ?, ?, ?, 'LS')",
            id, day, close, volume,
        )
        if (prevClose != null) {
            jdbc.update("INSERT INTO daily_price (stock_id, trade_date, close_price, volume, source) VALUES (?, ?, ?, 1, 'LS')",
                id, prev, prevClose)
        }
        val netCols = flowColumns.joinToString(", ") { "${it}_net" }
        val priceCols = flowColumns.joinToString(", ") { "${it}_price" }
        val marks = (1..flowColumns.size * 2).joinToString(", ") { "?" }
        jdbc.update(
            "INSERT INTO daily_investor_flow (stock_id, trade_date, $netCols, $priceCols, source) VALUES (?, ?, $marks, 'LS')",
            id, day,
            *flowColumns.map { net[it] ?: 0L }.toTypedArray(),
            *flowColumns.map { col -> if ((net[col] ?: 0L) != 0L) (price[col] ?: close) else null }.toTypedArray(),
        )
    }

    @BeforeEach
    fun seed() {
        // 고가주: 외국인 1만 주 × 50만 원 = 50억 원
        stock("000001", "고가주", "KOSPI", close = 500_000, prevClose = 490_000, volume = 100_000,
            net = mapOf("foreign_total" to 10_000))
        // 저가주: 외국인 100만 주 × 1,000원 = 10억 원 (수량은 가장 많지만 금액은 작다)
        stock("000002", "저가주", "KOSDAQ", close = 1_000, prevClose = 1_000, volume = 5_000_000,
            net = mapOf("foreign_total" to 1_000_000))
        // 중간: 외국인 3만 주 × 10만 원 = 30억 원, 개인은 순매도
        stock("000003", "중간주", "KOSPI", close = 100_000, prevClose = null, volume = 300_000,
            net = mapOf("foreign_total" to 30_000, "individual" to -40_000))
        // 외국인 순매도 종목. 기관은 세부 합 2만 주(× 5만 원 = 10억), 기관계는 국가 포함 3만 주로 일부러 다르게
        stock("000004", "매도주", "KOSDAQ", close = 50_000, prevClose = 50_000, volume = 400_000,
            net = mapOf("foreign_total" to -50_000, "pension_fund" to 15_000, "investment_trust" to 5_000,
                "state" to 10_000, "institution_total" to 30_000))
    }

    @AfterEach
    fun clean() = jdbc.execute("TRUNCATE daily_investor_flow, daily_price, stock, company RESTART IDENTITY CASCADE")

    private fun codes(query: String): List<String> {
        val result = mvc.get().uri("/api/rankings/investor-flow?$query").exchange()
        assertThat(result).hasStatusOk()
        @Suppress("UNCHECKED_CAST")
        return assertThat(result).bodyJson().extractingPath("$.items[*].code").actual() as List<String>
    }

    @Test
    fun `기본은 외국인 순매수 금액 상위, 저가주는 수량이 많아도 아래`() {
        assertThat(codes("")).containsExactly("000001", "000003", "000002")
        assertThat(codes("metric=VOLUME")).containsExactly("000002", "000003", "000001")
    }

    @Test
    fun `항목 값 - 금액 추정, 거래량 비중, 등락률, 기본 날짜`() {
        val json = assertThat(mvc.get().uri("/api/rankings/investor-flow").exchange()).bodyJson()
        json.extractingPath("$.date").isEqualTo("2026-12-22")
        json.extractingPath("$.investor").isEqualTo("FOREIGN")
        json.extractingPath("$.items[0].rank").isEqualTo(1)
        json.extractingPath("$.items[0].netVolume").isEqualTo(10_000)
        json.extractingPath("$.items[0].netValueEstimateMil").isEqualTo(5_000)     // 50억 원
        json.extractingPath("$.items[0].volumeSharePct").isEqualTo(10.0)
        json.extractingPath("$.items[0].changeRate").isEqualTo(2.04)               // 490,000 → 500,000
        json.extractingPath("$.items[1].changeRate").isNull()                      // 전일 종가 없음
    }

    @Test
    fun `순매도 상위, 시장 필터`() {
        assertThat(codes("side=SELL")).containsExactly("000004")
        assertThat(codes("investor=INDIVIDUAL&side=SELL")).containsExactly("000003")
        assertThat(codes("market=KOSDAQ")).containsExactly("000002")
    }

    @Test
    fun `기관은 세부 7개 합 (기관계 아님)`() {
        val json = assertThat(mvc.get().uri("/api/rankings/investor-flow?investor=INSTITUTION").exchange()).bodyJson()
        json.extractingPath("$.items[*].code").isEqualTo(listOf("000004"))
        json.extractingPath("$.items[0].netVolume").isEqualTo(20_000)              // 30,000(국가 포함) 아님
        json.extractingPath("$.items[0].netValueEstimateMil").isEqualTo(1_000)
    }

    @Test
    fun `수급 없는 날은 빈 목록, 잘못된 값은 400`() {
        val empty = assertThat(mvc.get().uri("/api/rankings/investor-flow?date=2026-01-01").exchange()).bodyJson()
        empty.extractingPath("$.items").asArray().isEmpty()
        assertThat(mvc.get().uri("/api/rankings/investor-flow?investor=ALIEN")).hasStatus(HttpStatus.BAD_REQUEST)
        assertThat(mvc.get().uri("/api/rankings/investor-flow?limit=101")).hasStatus(HttpStatus.BAD_REQUEST)
        assertThat(codes("limit=1")).hasSize(1)
    }
}
