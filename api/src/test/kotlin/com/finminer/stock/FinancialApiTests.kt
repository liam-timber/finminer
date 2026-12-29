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

/** 재무제표 조회 API (#181). 실제 PostgreSQL 17 (Testcontainers), Flyway V1~V9. */
@SpringBootTest
@AutoConfigureMockMvc
@Import(TestcontainersConfiguration::class)
@TestPropertySource(properties = ["REDIS_HOST=localhost", "REDIS_PORT=6379", "REDIS_PASSWORD="])
class FinancialApiTests {

    @Autowired lateinit var mvc: MockMvcTester
    @Autowired lateinit var jdbc: JdbcTemplate

    private var company = 0

    @BeforeEach
    fun seed() {
        company = jdbc.queryForObject("INSERT INTO company (corp_code, name) VALUES ('00126380', '삼성전자') RETURNING id", Int::class.java)!!
        for ((code, isin) in listOf("005930" to "KR7005930003", "005935" to "KR7005931001")) {
            jdbc.update("""INSERT INTO stock (stock_code, isin, name, market, stock_type, company_id, source)
                           VALUES (?, ?, ?, 'KOSPI', 'COMMON', ?, 'LS')""", code, isin, code, company)
        }
        jdbc.update("INSERT INTO stock (stock_code, isin, name, market, stock_type, source) VALUES ('999999', 'KR7999999998', 'x', 'KOSPI', 'COMMON', 'LS')")
        // 2024 사업보고서: 원본(2025-03-12 공시) → 정정본(2025-06-02). 둘 다 저장된 경우 (매일 수집으로 쌓인 버전)
        val original = report("20250311001085", "2025-03-12", "2025-03-12", 2024, "ANNUAL", "2024-12-31", latest = false)
        val corrected = report("20250601000009", "2025-06-02", "2025-03-12", 2024, "ANNUAL", "2024-12-31", latest = true)
        val q1 = report("20250515000001", "2025-05-16", "2025-05-16", 2025, "Q1", "2025-03-31", latest = true)
        items(original, "300", "30")
        items(corrected, "301", "31")
        items(q1, "80", "7")
    }

    @AfterEach
    fun clean() {
        jdbc.execute("TRUNCATE financial_item, financial_report, fs_account, disclosure, stock, company RESTART IDENTITY CASCADE")
    }

    private fun report(rcept: String, available: String, first: String, year: Int, code: String, end: String, latest: Boolean): Long {
        val did = jdbc.queryForObject(
            """INSERT INTO disclosure (rcept_no, company_id, report_name, category, rcept_date, available_date)
               VALUES (?, ?, '사업보고서', 'PERIODIC', CAST(? AS date), CAST(? AS date)) RETURNING id""",
            Long::class.java, rcept, company, available, available)!!
        return jdbc.queryForObject(
            """INSERT INTO financial_report (company_id, fiscal_year, report_code, fs_div, period_end, disclosure_id,
                                             available_date, first_available_date, is_latest)
               VALUES (?, ?, ?, 'CFS', CAST(? AS date), ?, CAST(? AS date), CAST(? AS date), ?) RETURNING id""",
            Long::class.java, company, year, code, end, did, available, first, latest)!!
    }

    private fun account(st: String, id: String, name: String): Int = jdbc.queryForObject(
        """INSERT INTO fs_account (statement_type, account_id, account_name) VALUES (?, ?, ?)
           ON CONFLICT (statement_type, account_id, account_name) DO UPDATE SET account_name = EXCLUDED.account_name RETURNING id""",
        Int::class.java, st, id, name)!!

    private fun items(reportId: Long, revenue: String, operating: String) {
        val rows = listOf(
            Triple(account("BS", "ifrs-full_Assets", "자산총계"), "514531948000000", 1),
            Triple(account("CIS", "ifrs-full_Revenue", "매출액"), "${revenue}000000000000", 1),   // 손익을 CIS로 내는 회사
            Triple(account("IS", "dart_OperatingIncomeLoss", "영업이익"), "${operating}000000000000", 2),
            Triple(account("IS", "-표준계정코드 미사용-", "기타영업수익"), "1", 3),
        )
        for ((acc, amount, ord) in rows) {
            jdbc.update("INSERT INTO financial_item (financial_report_id, fs_account_id, amount, ord) VALUES (?, ?, ?, ?)",
                reportId, acc, BigDecimal(amount), ord)
        }
    }

    @Test
    fun `요약 지표는 최신 버전, 표준 계정 코드로 고르고 손익은 CIS도 본다`() {
        val json = assertThat(mvc.get().uri("/api/stocks/005930/financials").exchange()).bodyJson()
        json.extractingPath("$.periods[*].reportCode").isEqualTo(listOf("ANNUAL", "Q1"))   // 기간 끝 순
        json.extractingPath("$.periods[0].rceptNo").isEqualTo("20250601000009")            // 정정본
        json.extractingPath("$.periods[0].corrected").isEqualTo(true)
        json.extractingPath("$.periods[0].availableDate").isEqualTo("2025-06-02")
        json.extractingPath("$.periods[0].firstAvailableDate").isEqualTo("2025-03-12")
        json.extractingPath("$.periods[0].metrics.revenue").isEqualTo(301000000000000)
        json.extractingPath("$.periods[0].metrics.operatingIncome").isEqualTo(31000000000000)
        json.extractingPath("$.periods[0].metrics.totalAssets").isEqualTo(514531948000000)
        json.extractingPath("$.periods[0].metrics.netIncome").isNull()                    // 표준 계정이 없으면 null
        json.extractingPath("$.periods[1].corrected").isEqualTo(false)

        val annual = assertThat(mvc.get().uri("/api/stocks/005935/financials?report=ANNUAL").exchange()).bodyJson()
        annual.extractingPath("$.periods[*].reportCode").isEqualTo(listOf("ANNUAL"))       // 우선주도 같은 회사 재무
    }

    @Test
    fun `asOf는 그날까지 공시된 버전`() {
        // 2025-04-01: 원본만 공시됨, 1분기는 아직
        val json = assertThat(mvc.get().uri("/api/stocks/005930/financials?asOf=2025-04-01").exchange()).bodyJson()
        json.extractingPath("$.periods[*].rceptNo").isEqualTo(listOf("20250311001085"))
        json.extractingPath("$.periods[0].metrics.revenue").isEqualTo(300000000000000)
        val none = assertThat(mvc.get().uri("/api/stocks/005930/financials?asOf=2025-01-01").exchange()).bodyJson()
        none.extractingPath("$.periods").asArray().isEmpty()
    }

    @Test
    fun `전체 재무제표는 BS IS CIS 순, 표시 순서대로`() {
        val json = assertThat(mvc.get().uri("/api/stocks/005930/financials/2024/ANNUAL").exchange()).bodyJson()
        json.extractingPath("$.period.rceptNo").isEqualTo("20250601000009")
        json.extractingPath("$.lines[*].statement").isEqualTo(listOf("BS", "IS", "IS", "CIS"))
        json.extractingPath("$.lines[*].accountName").isEqualTo(listOf("자산총계", "영업이익", "기타영업수익", "매출액"))
        json.extractingPath("$.lines[2].accountId").isEqualTo("-표준계정코드 미사용-")
        val old = assertThat(mvc.get().uri("/api/stocks/005930/financials/2024/ANNUAL?asOf=2025-04-01").exchange()).bodyJson()
        old.extractingPath("$.period.rceptNo").isEqualTo("20250311001085")
    }

    @Test
    fun `없는 종목·회사 없는 종목·없는 보고서는 404, 잘못된 값은 400`() {
        assertThat(mvc.get().uri("/api/stocks/123456/financials").exchange()).hasStatus(HttpStatus.NOT_FOUND)
        assertThat(mvc.get().uri("/api/stocks/999999/financials").exchange()).hasStatus(HttpStatus.NOT_FOUND)
        assertThat(mvc.get().uri("/api/stocks/005930/financials/2023/ANNUAL").exchange()).hasStatus(HttpStatus.NOT_FOUND)
        assertThat(mvc.get().uri("/api/stocks/005930/financials/2024/Q4").exchange()).hasStatus(HttpStatus.BAD_REQUEST)
        assertThat(mvc.get().uri("/api/stocks/005930/financials?report=YEAR").exchange()).hasStatus(HttpStatus.BAD_REQUEST)
    }
}
