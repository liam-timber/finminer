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
    @Autowired lateinit var env: org.springframework.core.env.Environment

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
        jdbc.execute("TRUNCATE daily_price_adjusted, price_adjustment_event, daily_investor_flow, daily_price, stock, company RESTART IDENTITY CASCADE")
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

    // ── 전 종목 목록 (#118) ─────────────────────────────

    private fun page(uri: String): Pair<Int, List<String>> {
        val result = mvc.get().uri(uri).exchange()
        assertThat(result).hasStatusOk()
        val json = assertThat(result).bodyJson()
        @Suppress("UNCHECKED_CAST")
        val items = json.extractingPath("$.items[*].code").actual() as List<String>
        val total = (json.extractingPath("$.total").actual() as Number).toInt()
        return total to items
    }

    @Test
    fun `목록은 거래대금 큰 순, 같으면 코드 순이고 페이지끼리 겹치거나 빠지지 않는다`() {
        stock("000080", "같은거래대금", "KOSPI", "COMMON", tradingValueMil = 500_000)   // 006400과 같음 → 코드 순
        stock("000300", "거래없음나", "KOSDAQ", "COMMON")                             // 거래대금 없음 → 맨 뒤, 코드 순
        stock("000100", "거래없음가", "KOSDAQ", "COMMON")
        index.refresh()

        val all = listOf("005935", "005930", "000660", "000080", "006400", "009150", "0001A0", "000100", "000300")
        assertThat(page("/api/stocks?size=100")).isEqualTo(9 to all)        // 상장폐지(123456)는 빠짐
        val pages = (1..4).map { page("/api/stocks?page=$it&size=3") }
        assertThat(pages.map { it.first }).containsOnly(9)
        assertThat(pages.flatMap { it.second }).isEqualTo(all)            // 겹치거나 빠지지 않음
        assertThat(pages[3].second).isEmpty()                             // 마지막 뒤: 빈 배열, total 그대로

        val first = assertThat(mvc.get().uri("/api/stocks").exchange()).bodyJson()   // 기본 page 1, size 20
        first.extractingPath("$.page").isEqualTo(1)
        first.extractingPath("$.size").isEqualTo(20)
        first.extractingPath("$.items[0]").isEqualTo(
            mapOf("code" to "005935", "name" to "삼성전자우", "market" to "KOSPI", "stockType" to "PREFERRED"))
    }

    @Test
    fun `거래대금 없는 종목이 섞여도 검색 정렬이 깨지지 않는다`() {
        stock("000990", "삼성테스트", "KOSPI", "COMMON")   // 거래대금 없음 (Long과 Int를 섞어 비교하면 ClassCastException)
        index.refresh()
        assertThat(codes("삼성")).endsWith("000990")
    }

    @Test
    fun `목록 page·size 범위 밖은 400`() {
        for (q in listOf("page=0", "page=-1", "size=0", "size=101", "page=abc")) {
            assertThat(mvc.get().uri("/api/stocks?$q")).hasStatus(HttpStatus.BAD_REQUEST)
        }
        assertThat(mvc.get().uri("/api/stocks?size=100")).hasStatusOk()
        assertThat(page("/api/stocks?page=2147483647&size=100")).isEqualTo(6 to emptyList<String>())   // 큰 page도 오버플로 없이 빈 페이지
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

    // ── 일봉 (#22) ────────────────────────────────────

    private fun bars(uri: String): List<Map<String, Any?>> {
        val result = mvc.get().uri(uri).exchange()
        assertThat(result).hasStatusOk()
        @Suppress("UNCHECKED_CAST")
        return assertThat(result).bodyJson().extractingPath("$.bars").actual() as List<Map<String, Any?>>
    }

    private fun insertBars(code: String, days: List<LocalDate>, noTradeDay: LocalDate? = null) {
        val id = jdbc.queryForObject("SELECT id FROM stock WHERE stock_code = ? AND delisted_date IS NULL", Int::class.java, code)!!
        jdbc.batchUpdate(
            """INSERT INTO daily_price (stock_id, trade_date, open_price, high_price, low_price, close_price, volume, source)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'LS') ON CONFLICT DO NOTHING""",
            days.map { d ->
                val halted = d == noTradeDay
                arrayOf<Any?>(id, d, if (halted) null else 100, if (halted) null else 110, if (halted) null else 90, 105, if (halted) 0L else 1000L)
            },
        )
    }

    @Test
    fun `일봉 기본은 최근 거래일까지 1년, 오름차순, 차트 형식`() {
        // seed: 2026-12-19, 12-22. 1년 넘은 날(2025-12-01)은 기본 기간에서 빠진다
        insertBars("005930", listOf(LocalDate.of(2025, 12, 1), LocalDate.of(2026, 1, 5)))
        val result = mvc.get().uri("/api/stocks/005930/daily").exchange()
        assertThat(result).hasStatusOk()
        val json = assertThat(result).bodyJson()
        json.extractingPath("$.code").isEqualTo("005930")
        json.extractingPath("$.adjusted").isEqualTo(false)
        json.extractingPath("$.bars[*].time").isEqualTo(listOf("2026-01-05", "2026-12-19", "2026-12-22"))
        json.extractingPath("$.bars[2].close").isEqualTo(186200)
        json.extractingPath("$.bars[2].open").isEqualTo(180500)
    }

    @Test
    fun `기간 지정과 거래 없는 날`() {
        val halted = LocalDate.of(2026, 1, 6)
        insertBars("005930", listOf(LocalDate.of(2026, 1, 5), halted), noTradeDay = halted)
        val got = bars("/api/stocks/005930/daily?from=2026-01-01&to=2026-01-31")
        assertThat(got.map { it["time"] }).containsExactly("2026-01-05", "2026-01-06")
        assertThat(got[1]["open"]).isNull()      // 거래정지: 시·고·저 없음, 종가만
        assertThat(got[1]["close"]).isEqualTo(105)
        assertThat(got[1]["volume"]).isEqualTo(0)
    }

    @Test
    fun `일봉 오류 - 없는 종목 404, 거꾸로 된 기간 400`() {
        assertThat(mvc.get().uri("/api/stocks/999999/daily")).hasStatus(HttpStatus.NOT_FOUND)
        assertThat(mvc.get().uri("/api/stocks/005930/daily?from=2026-12-22&to=2026-01-01")).hasStatus(HttpStatus.BAD_REQUEST)
        assertThat(mvc.get().uri("/api/stocks/005930/daily?from=2026-13-01")).hasStatus(HttpStatus.BAD_REQUEST)
    }

    @Test
    fun `수정주가 - 수집기가 계산한 daily_price_adjusted를 읽고 총수익을 함께 준다`() {
        // 005930 2018-05-04 50:1 분할 모양 (계산은 수집기 calc.price_adjusted, 여기서는 그 결과를 넣어 둔다)
        val id = jdbc.queryForObject("SELECT id FROM stock WHERE stock_code = '005930' AND delisted_date IS NULL", Int::class.java)!!
        jdbc.update(
            """INSERT INTO daily_price (stock_id, trade_date, open_price, high_price, low_price, close_price, volume, source)
               VALUES (?, '2018-05-03', 2650000, 2660000, 2600000, 2650000, 1000, 'LS'),
                      (?, '2018-05-04', 53000, 53900, 51800, 51900, 39565391, 'LS')""",
            id, id,
        )
        jdbc.update(
            """INSERT INTO price_adjustment_event (stock_id, event_date, ratio, method, source)
               VALUES (?, '2018-05-04', 0.02, 'BASE_PRICE', 'LS'), (?, '2026-12-22', 0.9103, 'BASE_PRICE', 'LS')""",
            id, id,
        )
        jdbc.update(
            """INSERT INTO daily_price_adjusted (stock_id, trade_date, adjust_factor, adj_open, adj_high, adj_low, adj_close,
                                                adj_volume, daily_return, total_return_index)
               VALUES (?, '2018-05-03', 0.018206, 48245.9000, 48427.9600, 47335.6000, 48245.9000, 54927, NULL, 1),
                      (?, '2018-05-04', 0.9103, 48245.9000, 49065.1700, 47153.5400, 47244.5700, 43464123, -0.020754716981, 0.979245283019),
                      (?, '2026-12-19', 0.9103, 162937.0000, 164675.2700, 160117.7700, 164582.2400, 20991107, 0.1, 1.077169811321),
                      (?, '2026-12-22', 1, 180500.0000, 187200.0000, 177300.0000, 186200.0000, 19890148, 0.131360000000, 1.218667924528)""",
            id, id, id, id,
        )
        val result = mvc.get().uri("/api/stocks/005930/daily?from=2018-05-01&to=2026-12-31&adjusted=true").exchange()
        assertThat(result).hasStatusOk()
        val json = assertThat(result).bodyJson()
        json.extractingPath("$.adjusted").isEqualTo(true)
        json.extractingPath("$.bars[*].time").isEqualTo(listOf("2018-05-03", "2018-05-04", "2026-12-19", "2026-12-22"))
        json.extractingPath("$.bars[0].close").isEqualTo(48245.90)               // 소수 둘째 자리
        json.extractingPath("$.bars[0].volume").isEqualTo(54927)
        json.extractingPath("$.bars[0].dailyReturn").isNull()                    // 첫날
        json.extractingPath("$.bars[0].totalReturnIndex").isEqualTo(1)
        json.extractingPath("$.bars[1].close").isEqualTo(47244.57)
        json.extractingPath("$.bars[1].dailyReturn").isEqualTo(-0.020754716981)
        json.extractingPath("$.bars[3].totalReturnIndex").isEqualTo(1.218667924528)
        json.extractingPath("$.adjustments[*].ratio").isEqualTo(listOf(0.02, 0.9103))

        // 원주가에는 총수익 필드가 없다
        val raw = assertThat(mvc.get().uri("/api/stocks/005930/daily?from=2018-05-01&to=2018-05-31").exchange()).bodyJson()
        raw.extractingPath("$.bars[0].close").isEqualTo(2650000)
        raw.extractingPath("$.bars[0].totalReturnIndex").isNull()
        raw.extractingPath("$.adjustments").isEqualTo(emptyList<Any>())
        val early = assertThat(mvc.get().uri("/api/stocks/005930/daily?from=2018-05-01&to=2018-05-31&adjusted=true").exchange()).bodyJson()
        early.extractingPath("$.bars[0].close").isEqualTo(48245.90)
        early.extractingPath("$.adjustments[*].date").isEqualTo(listOf("2018-05-04"))
    }

    @Test
    fun `수정주가가 아직 계산되지 않은 종목은 원주가를 adjusted=false로`() {
        val json = assertThat(mvc.get().uri("/api/stocks/005930/daily?from=2026-12-01&to=2026-12-31&adjusted=true").exchange()).bodyJson()
        json.extractingPath("$.adjusted").isEqualTo(false)
        json.extractingPath("$.bars[*].close").isEqualTo(listOf(180800, 186200))
    }

    @Test
    fun `최대 개수를 넘는 기간은 400`() {
        val start = LocalDate.of(1980, 1, 1)
        insertBars("006400", (0 until StockController.MAX_BARS + 1).map { start.plusDays(it.toLong()) })
        assertThat(mvc.get().uri("/api/stocks/006400/daily?from=1980-01-01&to=2030-12-31")).hasStatus(HttpStatus.BAD_REQUEST)
        assertThat(bars("/api/stocks/006400/daily?from=1980-01-01&to=2010-12-31")).hasSizeLessThanOrEqualTo(StockController.MAX_BARS)
    }

    @Test
    fun `큰 응답은 gzip으로 압축`() {
        val start = LocalDate.of(2000, 1, 1)
        insertBars("009150", (0 until 500).map { start.plusDays(it.toLong()) })
        val result = mvc.get().uri("/api/stocks/009150/daily?from=2000-01-01&to=2001-12-31")
            .header(HttpHeaders.ACCEPT_ENCODING, "gzip").exchange()
        assertThat(result).hasStatusOk()
        // MockMvc는 서블릿 컨테이너 압축을 거치지 않아 설정 값만 확인한다 (실제 압축은 bootRun에서 확인)
        assertThat(env.getProperty("server.compression.enabled")).isEqualTo("true")
    }

    // ── 투자자 수급 (#104) ────────────────────────────

    private val flowColumns = listOf(
        "private_equity", "financial_investment", "insurance", "investment_trust", "bank", "other_financial",
        "pension_fund", "other_corporation", "individual", "registered_foreign", "unregistered_foreign", "state",
        "institution_total", "foreign_total", "other_total",
    )

    /** 순매수량만 넣는다 (단가는 NULL). 빠진 투자자는 0 */
    private fun insertFlow(code: String, date: LocalDate, net: Map<String, Long>) {
        val id = jdbc.queryForObject("SELECT id FROM stock WHERE stock_code = ? AND delisted_date IS NULL", Int::class.java, code)!!
        val cols = flowColumns.joinToString(", ") { "${it}_net" }
        val marks = flowColumns.joinToString(", ") { "?" }
        jdbc.update(
            "INSERT INTO daily_investor_flow (stock_id, trade_date, $cols, source) VALUES (?, ?, $marks, 'LS')",
            id, date, *flowColumns.map { net[it] ?: 0L }.toTypedArray(),
        )
    }

    @Test
    fun `기관은 세부 7개 합이고 LS 기관계(국가 포함)를 쓰지 않는다`() {
        // 2018-11 이전 LS 형태: 기관계 = 세부 합 3,000 + 국가 500 = 3,500 (국가가 기관계와 기타계에 이중 집계)
        insertFlow("005930", LocalDate.of(2026, 12, 22), mapOf(
            "financial_investment" to 1_000, "insurance" to 500, "investment_trust" to 400, "private_equity" to 300,
            "bank" to 200, "other_financial" to 100, "pension_fund" to 500,
            "state" to 500, "institution_total" to 3_500,
            "individual" to -2_000, "registered_foreign" to -1_200, "unregistered_foreign" to -100,
            "foreign_total" to -1_300, "other_corporation" to -200, "other_total" to 300,
        ))
        val result = mvc.get().uri("/api/stocks/005930/investor-flow?from=2026-12-22&to=2026-12-22").exchange()
        assertThat(result).hasStatusOk()
        val json = assertThat(result).bodyJson()
        json.extractingPath("$.unit").isEqualTo("SHARES")
        json.extractingPath("$.days[0].status").isEqualTo("OK")
        json.extractingPath("$.days[0].institution").isEqualTo(3_000)        // 3,500 아님
        json.extractingPath("$.days[0].state").isEqualTo(500)
        json.extractingPath("$.days[0].foreign").isEqualTo(-1_300)
        json.extractingPath("$.days[0].individual").isEqualTo(-2_000)
        json.extractingPath("$.days[0].institutionDetail.pensionFund").isEqualTo(500)
    }

    @Test
    fun `수급이 없는 날은 0이 아니라 상태로 표시`() {
        val halted = LocalDate.of(2026, 1, 6)
        insertBars("005930", listOf(LocalDate.of(2026, 1, 5), halted), noTradeDay = halted)
        insertFlow("005930", LocalDate.of(2026, 12, 22), mapOf("individual" to 10, "foreign_total" to -10))
        // 2026-01-05: 거래 있음·수급 없음 → MISSING, 01-06: 거래량 0 → NO_TRADE, 12-19: 수급 없음 → MISSING, 12-22: OK
        val result = mvc.get().uri("/api/stocks/005930/investor-flow?from=2026-01-01&to=2026-12-31").exchange()
        assertThat(result).hasStatusOk()
        val json = assertThat(result).bodyJson()
        json.extractingPath("$.days[*].date").isEqualTo(listOf("2026-01-05", "2026-01-06", "2026-12-19", "2026-12-22"))
        json.extractingPath("$.days[*].status").isEqualTo(listOf("MISSING", "NO_TRADE", "MISSING", "OK"))
        json.extractingPath("$.days[0].individual").isNull()
        json.extractingPath("$.days[3].individual").isEqualTo(10)
    }

    @Test
    fun `수급 기본 기간은 최근 거래일까지 1년, 오류는 404·400`() {
        insertBars("005930", listOf(LocalDate.of(2025, 12, 1)))
        val result = mvc.get().uri("/api/stocks/005930/investor-flow").exchange()
        assertThat(result).hasStatusOk()
        assertThat(result).bodyJson().extractingPath("$.days[*].date").isEqualTo(listOf("2026-12-19", "2026-12-22"))
        assertThat(mvc.get().uri("/api/stocks/999999/investor-flow")).hasStatus(HttpStatus.NOT_FOUND)
        assertThat(mvc.get().uri("/api/stocks/005930/investor-flow?from=2026-12-22&to=2026-01-01")).hasStatus(HttpStatus.BAD_REQUEST)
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
        assertThat(body).contains("\"/api/stocks\"", "/api/market/calendar", "/api/stocks/search", "/api/stocks/{code}", "/api/stocks/{code}/daily",
            "/api/stocks/{code}/investor-flow", "StockSearchResponse", "StockDetail", "DailyBarsResponse",
            "InvestorFlowResponse", "NO_TRADE", "MISSING")
        assertThat(body).doesNotContain("/actuator")
    }
}
