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
import org.springframework.http.HttpHeaders
import org.springframework.http.HttpStatus
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.test.context.TestPropertySource
import org.springframework.test.web.servlet.assertj.MockMvcTester
import java.time.LocalDate

/** 종목 검색·상세 API (#21), CORS·OpenAPI (#100). 실제 PostgreSQL 17 (Testcontainers)에 Flyway V1~V3 적용. */
@SpringBootTest
@AutoConfigureMockMvc
@Import(TestcontainersConfiguration::class)
@TestPropertySource(properties = ["REDIS_HOST=localhost", "REDIS_PORT=6379", "REDIS_PASSWORD="])
class StockApiTests {

    @Autowired lateinit var mvc: MockMvcTester
    @Autowired lateinit var jdbc: JdbcTemplate
    @Autowired lateinit var index: StockSearchIndex

    @BeforeEach
    fun seed() {
        // 이름, 코드, 시장, 유형, 최근 거래대금(백만 원). 삼성전자우 거래대금을 일부러 더 크게: 순위가 거래대금보다 먼저인지 보려고
        stock("005930", "삼성전자", "KOSPI", "COMMON", tradingValueMil = 3_600_000)
        stock("005935", "삼성전자우", "KOSPI", "PREFERRED", tradingValueMil = 9_000_000)
        stock("006400", "삼성SDI", "KOSPI", "COMMON", tradingValueMil = 500_000)
        stock("000660", "SK하이닉스", "KOSPI", "COMMON", tradingValueMil = 2_000_000)
        stock("0001A0", "덕양에너젠", "KOSDAQ", "COMMON", tradingValueMil = 10_000)
        stock("009150", "삼성전기", "KOSPI", "COMMON", tradingValueMil = 400_000)
        stock("123456", "폐지된삼성", "KOSDAQ", "COMMON", delisted = LocalDate.of(2020, 1, 2), tradingValueMil = 99_999_999)
        index.refresh()
    }

    @AfterEach
    fun clean() {
        jdbc.execute("TRUNCATE daily_price, stock, company RESTART IDENTITY CASCADE")
        index.refresh()
    }

    private fun stock(code: String, name: String, market: String, type: String,
                      delisted: LocalDate? = null, tradingValueMil: Long? = null) {
        val id = jdbc.queryForObject(
            """INSERT INTO stock (stock_code, isin, name, market, stock_type, delisted_date, source)
               VALUES (?, ?, ?, ?, ?, ?, 'LS') RETURNING id""",
            Int::class.java, code, "KR7${code}00${code.last()}".take(12).padEnd(12, '0'), name, market, type, delisted,
        )!!
        if (tradingValueMil != null) {
            jdbc.update(
                """INSERT INTO daily_price (stock_id, trade_date, open_price, high_price, low_price, close_price, volume,
                                            trading_value_mil, source)
                   VALUES (?, '2026-12-19', 179000, 180900, 175900, 180800, 19108020, ?, 'LS'),
                          (?, '2026-12-22', 180500, 187200, 177300, 186200, 19890148, ?, 'LS')""",
                id, tradingValueMil, id, tradingValueMil,
            )
        }
    }

    private fun codes(q: String, limit: Int = 20): List<String> {
        val result = mvc.get().uri("/api/stocks/search?q={q}&limit={limit}", q, limit).exchange()
        assertThat(result).hasStatusOk()
        @Suppress("UNCHECKED_CAST")
        return (assertThat(result).bodyJson().extractingPath("$.items[*].code").actual() as List<String>)
    }

    // ── 검색 ──────────────────────────────────────────

    @Test
    fun `정확히 일치가 거래대금보다 먼저, 같은 순위는 거래대금 순`() {
        // 삼성전자(정확히 일치) → 앞부분 일치는 거래대금 순(삼성전자우 9조 > 삼성SDI > 삼성전기)
        assertThat(codes("삼성전자")).containsExactly("005930", "005935")
        assertThat(codes("삼성")).containsExactly("005935", "005930", "006400", "009150")
    }

    @Test
    fun `중간 일치는 앞부분 일치 뒤`() {
        assertThat(codes("전자")).containsExactly("005935", "005930")     // 둘 다 중간 일치, 거래대금 순
        assertThat(codes("전")).containsExactly("005935", "005930", "009150") // 전부 중간 일치 → 거래대금 순
    }

    @Test
    fun `초성과 글자 혼합`() {
        assertThat(codes("ㅅㅅㅈㅈ")).containsExactly("005930", "005935")  // 초성 4자 = 삼성전자 정확히 일치가 먼저
        assertThat(codes("ㅅㅅㅈㅈㅇ")).containsExactly("005935")          // 삼성전자우 정확히 일치
        assertThat(codes("삼ㅅㅈㄱ")).containsExactly("009150")            // 삼성전기
    }

    @Test
    fun `띄어쓰기·대소문자 무시, 종목코드`() {
        assertThat(codes("sk 하이닉스")).containsExactly("000660")
        assertThat(codes("005930")).first().isEqualTo("005930")
        assertThat(codes("0001a0")).containsExactly("0001A0")             // 영문 섞인 신규 코드, 소문자 입력
    }

    @Test
    fun `macOS 자모 분리(NFD) 입력도 찾는다`() {
        val nfd = java.text.Normalizer.normalize("삼성전자", java.text.Normalizer.Form.NFD)
        assertThat(codes(nfd)).first().isEqualTo("005930")
    }

    @Test
    fun `상장폐지 종목은 검색되지 않는다`() {
        assertThat(codes("폐지")).isEmpty()
    }

    @Test
    fun `검색어 검증`() {
        assertThat(mvc.get().uri("/api/stocks/search?q=")).hasStatus(HttpStatus.BAD_REQUEST)
        assertThat(mvc.get().uri("/api/stocks/search?q=삼성&limit=51")).hasStatus(HttpStatus.BAD_REQUEST)
        assertThat(codes("삼", limit = 2)).hasSize(2)
    }

    // ── 상세 ──────────────────────────────────────────

    @Test
    fun `상세는 최근 시세와 전일 대비`() {
        val result = mvc.get().uri("/api/stocks/005930").exchange()
        assertThat(result).hasStatusOk()
        val json = assertThat(result).bodyJson()
        json.extractingPath("$.name").isEqualTo("삼성전자")
        json.extractingPath("$.market").isEqualTo("KOSPI")
        json.extractingPath("$.latest.date").isEqualTo("2026-12-22")
        json.extractingPath("$.latest.close").isEqualTo(186200)
        json.extractingPath("$.latest.previousClose").isEqualTo(180800)
        json.extractingPath("$.latest.change").isEqualTo(5400)
        json.extractingPath("$.latest.changeRate").isEqualTo(2.99)
        json.extractingPath("$.latest.tradingValueMil").isEqualTo(3_600_000)
    }

    @Test
    fun `없는 코드는 404, 잘못된 코드는 400 (problem+json)`() {
        val missing = mvc.get().uri("/api/stocks/999999").exchange()
        assertThat(missing).hasStatus(HttpStatus.NOT_FOUND)
        assertThat(missing).headers().hasValue(HttpHeaders.CONTENT_TYPE, "application/problem+json")
        assertThat(mvc.get().uri("/api/stocks/12345")).hasStatus(HttpStatus.BAD_REQUEST)
    }

    // ── CORS·OpenAPI (#100) ───────────────────────────

    @Test
    fun `허용한 출처만 CORS 사전 요청 통과`() {
        val allowed = mvc.options().uri("/api/stocks/search?q=삼성")
            .header(HttpHeaders.ORIGIN, "http://localhost:5173")
            .header(HttpHeaders.ACCESS_CONTROL_REQUEST_METHOD, "GET").exchange()
        assertThat(allowed).hasStatusOk()
        assertThat(allowed).headers().hasValue(HttpHeaders.ACCESS_CONTROL_ALLOW_ORIGIN, "http://localhost:5173")

        val other = mvc.options().uri("/api/stocks/search?q=삼성")
            .header(HttpHeaders.ORIGIN, "https://evil.example")
            .header(HttpHeaders.ACCESS_CONTROL_REQUEST_METHOD, "GET").exchange()
        assertThat(other).hasStatus(HttpStatus.FORBIDDEN)
    }

    @Test
    fun `OpenAPI 명세에 종목 API가 있다`() {
        val result = mvc.get().uri("/v3/api-docs").exchange()
        assertThat(result).hasStatusOk()
        val body = result.response.contentAsString
        assertThat(body).contains("/api/stocks/search", "/api/stocks/{code}", "StockSearchResponse", "StockDetail")
        assertThat(body).doesNotContain("/actuator")
    }
}
