package com.finminer.stock

import io.swagger.v3.oas.annotations.Operation
import io.swagger.v3.oas.annotations.Parameter
import io.swagger.v3.oas.annotations.tags.Tag
import jakarta.validation.constraints.Max
import jakarta.validation.constraints.Min
import jakarta.validation.constraints.Pattern
import org.springframework.format.annotation.DateTimeFormat
import org.springframework.http.HttpStatus
import org.springframework.jdbc.core.simple.JdbcClient
import org.springframework.stereotype.Repository
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController
import org.springframework.web.server.ResponseStatusException
import java.math.BigDecimal
import java.time.LocalDate

/*
 * 재무제표 조회 (#181). 원천은 수집기 dart.financial (#17, DART 단일회사 전체 재무제표).
 * - 2015 사업연도부터. 연결(CFS) 우선, 연결이 없는 회사는 별도(OFS)
 * - PIT: 기본은 최신 버전(is_latest). asOf를 주면 available_date <= asOf인 버전 중 최신
 *   백필로 받은 정정본은 정정일이 available_date (보수적), 원본 공시일은 firstAvailableDate
 * - 금액은 원 단위, 받은 그대로. 분기 손익은 3개월 값 (4분기 3개월치는 따로 없음, #30)
 */

/** DB CHECK 제약(chk_financial_report_code)과 같은 값 */
enum class ReportCode { Q1, H1, Q3, ANNUAL }

/** 보고서 고르기 */
enum class ReportFilter { ALL, ANNUAL, QUARTER }

data class FinancialMetrics(
    /** 매출 (ifrs-full_Revenue) */
    val revenue: BigDecimal?,
    /** 영업이익 (dart_OperatingIncomeLoss) */
    val operatingIncome: BigDecimal?,
    /** 당기순이익 (ifrs-full_ProfitLoss) */
    val netIncome: BigDecimal?,
    /** 지배주주 순이익 (ifrs-full_ProfitLossAttributableToOwnersOfParent). 별도재무제표에는 없음 */
    val netIncomeOwners: BigDecimal?,
    /** 자산총계 */
    val totalAssets: BigDecimal?,
    /** 부채총계 */
    val totalLiabilities: BigDecimal?,
    /** 자본총계 */
    val totalEquity: BigDecimal?,
    /** 지배주주 자본 (ifrs-full_EquityAttributableToOwnersOfParent). 별도재무제표에는 없음 */
    val equityOwners: BigDecimal?,
    /** 영업활동 현금흐름 (분기는 누적일 수 있음, 확인 필요) */
    val operatingCashFlow: BigDecimal?,
)

data class FinancialPeriod(
    val fiscalYear: Int,
    val reportCode: ReportCode,
    /** CFS 연결, OFS 별도 */
    val fsDiv: String,
    val periodEnd: LocalDate,
    /** 이 버전을 시장이 알 수 있게 된 날 (공시 다음 거래일). 백필 정정본은 정정일 */
    val availableDate: LocalDate,
    /** 그 보고서 원본의 공시 다음 거래일 */
    val firstAvailableDate: LocalDate,
    /** 정정본이면 true (availableDate > firstAvailableDate) */
    val corrected: Boolean,
    /** 이 버전의 공시 접수번호 (DART 공시 원문 링크에 쓴다) */
    val rceptNo: String,
    val currency: String,
    val metrics: FinancialMetrics,
)

data class FinancialsResponse(
    val code: String,
    /** null이면 최신 버전, 날짜면 그날까지 공시된 버전 */
    val asOf: LocalDate?,
    /** 기간 끝 날짜 오름차순, 같은 날은 Q1 → H1 → Q3 → ANNUAL */
    val periods: List<FinancialPeriod>,
)

data class FinancialLine(
    /** BS 재무상태표, IS 손익계산서, CIS 포괄손익계산서, CF 현금흐름표 */
    val statement: String,
    /** DART 표준 계정 코드. 회사 고유 계정은 "-표준계정코드 미사용-" */
    val accountId: String,
    val accountName: String,
    /** 당기 금액 (분기 손익은 3개월) */
    val amount: BigDecimal?,
    /** 당기 누적 (분기·반기 손익) */
    val cumulativeAmount: BigDecimal?,
    val ord: Int?,
)

data class FinancialStatementResponse(
    val code: String,
    val period: FinancialPeriod,
    /** 재무제표 구분(BS → IS → CIS → CF) 안에서 DART 표시 순서 */
    val lines: List<FinancialLine>,
)

@Repository
class FinancialQueryRepository(private val jdbc: JdbcClient) {

    private data class Head(
        val id: Long, val fiscalYear: Int, val reportCode: ReportCode, val fsDiv: String, val periodEnd: LocalDate,
        val availableDate: LocalDate, val firstAvailableDate: LocalDate, val rceptNo: String, val currency: String,
    )

    /** 보고서 버전 고르기: asOf 없으면 is_latest, 있으면 그날까지 공시된 버전 중 접수번호가 가장 늦은 것 */
    private fun heads(companyId: Int, asOf: LocalDate?, codes: List<String>, fiscalYear: Int? = null): List<Head> = jdbc.sql(
        """
        SELECT DISTINCT ON (f.fiscal_year, f.report_code, f.fs_div)
               f.id, f.fiscal_year, f.report_code, f.fs_div, f.period_end, f.available_date, f.first_available_date,
               d.rcept_no, f.currency
        FROM financial_report f JOIN disclosure d ON d.id = f.disclosure_id
        WHERE f.company_id = :cid AND f.report_code IN (:codes)
          AND (CAST(:year AS int) IS NULL OR f.fiscal_year = :year)
          AND (CASE WHEN CAST(:asOf AS date) IS NULL THEN f.is_latest ELSE f.available_date <= :asOf END)
        ORDER BY f.fiscal_year, f.report_code, f.fs_div, d.rcept_no DESC
        """.trimIndent(),
    ).param("cid", companyId).param("codes", codes).param("year", fiscalYear).param("asOf", asOf)
        .query { rs, _ ->
            Head(
                id = rs.getLong("id"), fiscalYear = rs.getInt("fiscal_year"),
                reportCode = ReportCode.valueOf(rs.getString("report_code")), fsDiv = rs.getString("fs_div"),
                periodEnd = rs.getObject("period_end", LocalDate::class.java),
                availableDate = rs.getObject("available_date", LocalDate::class.java),
                firstAvailableDate = rs.getObject("first_available_date", LocalDate::class.java),
                rceptNo = rs.getString("rcept_no"), currency = rs.getString("currency"),
            )
        }.list()

    /** 요약 지표: 보고서 목록 1쿼리 + 지표 계정 1쿼리 (보고서마다 따로 묻지 않는다) */
    fun findPeriods(companyId: Int, asOf: LocalDate?, filter: ReportFilter): List<FinancialPeriod> {
        val codes = when (filter) {
            ReportFilter.ALL -> ReportCode.entries.map { it.name }
            ReportFilter.ANNUAL -> listOf(ReportCode.ANNUAL.name)
            ReportFilter.QUARTER -> listOf(ReportCode.Q1.name, ReportCode.H1.name, ReportCode.Q3.name)
        }
        val heads = heads(companyId, asOf, codes)
        if (heads.isEmpty()) return emptyList()
        val values = jdbc.sql(
            """
            SELECT i.financial_report_id, a.account_id, a.statement_type, i.amount
            FROM financial_item i JOIN fs_account a ON a.id = i.fs_account_id
            WHERE i.financial_report_id IN (:ids) AND a.account_id IN (:accounts)
            """.trimIndent(),
        ).param("ids", heads.map { it.id }).param("accounts", METRIC_ACCOUNTS)
            .query { rs, _ -> Triple(rs.getLong(1), rs.getString(2) to rs.getString(3), rs.getBigDecimal(4)) }.list()
        val byReport = values.groupBy { it.first }
        return heads.map { h ->
            val v = byReport[h.id].orEmpty()
            // 손익은 IS 먼저, 없으면 CIS (손익계산서를 포괄손익계산서 하나로 내는 회사)
            fun pick(account: String, statements: List<String>): BigDecimal? =
                statements.firstNotNullOfOrNull { st -> v.firstOrNull { it.second == account to st }?.third }?.let(::plainDecimal)
            val pl = listOf("IS", "CIS")
            period(h, FinancialMetrics(
                revenue = pick("ifrs-full_Revenue", pl),
                operatingIncome = pick("dart_OperatingIncomeLoss", pl),
                netIncome = pick("ifrs-full_ProfitLoss", pl),
                netIncomeOwners = pick("ifrs-full_ProfitLossAttributableToOwnersOfParent", pl),
                totalAssets = pick("ifrs-full_Assets", listOf("BS")),
                totalLiabilities = pick("ifrs-full_Liabilities", listOf("BS")),
                totalEquity = pick("ifrs-full_Equity", listOf("BS")),
                equityOwners = pick("ifrs-full_EquityAttributableToOwnersOfParent", listOf("BS")),
                operatingCashFlow = pick("ifrs-full_CashFlowsFromUsedInOperatingActivities", listOf("CF")),
            ))
        }.sortedWith(compareBy({ it.periodEnd }, { it.reportCode.ordinal }))
    }

    fun findStatement(companyId: Int, fiscalYear: Int, code: ReportCode, asOf: LocalDate?): Pair<FinancialPeriod, List<FinancialLine>>? {
        val h = heads(companyId, asOf, listOf(code.name), fiscalYear).firstOrNull() ?: return null
        val lines = jdbc.sql(
            """
            SELECT a.statement_type, a.account_id, a.account_name, i.amount, i.cumulative_amount, i.ord
            FROM financial_item i JOIN fs_account a ON a.id = i.fs_account_id
            WHERE i.financial_report_id = :id
            ORDER BY CASE a.statement_type WHEN 'BS' THEN 1 WHEN 'IS' THEN 2 WHEN 'CIS' THEN 3 WHEN 'CF' THEN 4 ELSE 5 END,
                     i.ord NULLS LAST, a.account_name
            """.trimIndent(),
        ).param("id", h.id).query { rs, _ ->
            FinancialLine(
                statement = rs.getString("statement_type"), accountId = rs.getString("account_id"),
                accountName = rs.getString("account_name"),
                amount = rs.getBigDecimal("amount")?.let(::plainDecimal),
                cumulativeAmount = rs.getBigDecimal("cumulative_amount")?.let(::plainDecimal),
                ord = rs.getObject("ord") as Int?,
            )
        }.list()
        return period(h, EMPTY_METRICS) to lines
    }

    private fun period(h: Head, metrics: FinancialMetrics) = FinancialPeriod(
        fiscalYear = h.fiscalYear, reportCode = h.reportCode, fsDiv = h.fsDiv, periodEnd = h.periodEnd,
        availableDate = h.availableDate, firstAvailableDate = h.firstAvailableDate,
        corrected = h.availableDate.isAfter(h.firstAvailableDate), rceptNo = h.rceptNo, currency = h.currency,
        metrics = metrics,
    )

    companion object {
        val METRIC_ACCOUNTS = listOf(
            "ifrs-full_Revenue", "dart_OperatingIncomeLoss", "ifrs-full_ProfitLoss",
            "ifrs-full_ProfitLossAttributableToOwnersOfParent", "ifrs-full_Assets", "ifrs-full_Liabilities",
            "ifrs-full_Equity", "ifrs-full_EquityAttributableToOwnersOfParent",
            "ifrs-full_CashFlowsFromUsedInOperatingActivities",
        )
        private val EMPTY_METRICS = FinancialMetrics(null, null, null, null, null, null, null, null, null)
    }
}

/** 재무제표 (#181). 종목코드로 회사를 찾는다 (우선주도 같은 회사 재무). */
@Tag(name = "종목")
@RestController
@RequestMapping("/api/stocks")
class FinancialController(
    private val queries: StockQueryRepository,
    private val financials: FinancialQueryRepository,
) {

    @Operation(
        summary = "재무 요약 지표",
        description = "기간별 매출·영업이익·순이익·지배주주 순이익·자산·부채·자본·지배주주 자본·영업현금흐름 (원). " +
            "DART 표준 계정 코드로 고르므로, 회사가 다른 계정을 쓰면 null (표준화는 #30). " +
            "2015 사업연도부터, 연결 우선(없으면 별도, fsDiv). 분기 손익은 3개월 값이고 4분기 3개월치는 따로 없다. " +
            "기본은 최신 버전. asOf를 주면 그날까지 공시된 버전 중 최신 (백테스트용). " +
            "과거 정정공시는 최종본만 있어 정정일이 availableDate (corrected=true, 원본 공시일은 firstAvailableDate). " +
            "수집 중인 회사는 받은 기간만 나온다.",
    )
    @GetMapping("/{code}/financials")
    fun financials(
        @Parameter(description = "종목코드 (6자리)", example = "005930")
        @PathVariable @Pattern(regexp = StockController.CODE_PATTERN) code: String,
        @Parameter(description = "ALL 전부, ANNUAL 사업보고서만, QUARTER 분기·반기만")
        @RequestParam(defaultValue = "ALL") report: ReportFilter,
        @Parameter(description = "기준일 (그날까지 공시된 버전). 없으면 최신", example = "2024-06-30")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) asOf: LocalDate?,
    ): FinancialsResponse {
        val stockCode = code.uppercase()
        val companyId = companyId(stockCode)
        return FinancialsResponse(code = stockCode, asOf = asOf, periods = financials.findPeriods(companyId, asOf, report))
    }

    @Operation(
        summary = "전체 재무제표",
        description = "한 보고서의 재무상태표·손익계산서·포괄손익계산서·현금흐름표 전체 (자본변동표 제외), 받은 그대로. " +
            "DART 표시 순서. 회사 고유 계정은 accountId가 \"-표준계정코드 미사용-\". " +
            "기본은 최신 버전, asOf를 주면 그날까지 공시된 버전. 없는 보고서는 404.",
    )
    @GetMapping("/{code}/financials/{fiscalYear}/{reportCode}")
    fun statement(
        @Parameter(description = "종목코드 (6자리)", example = "005930")
        @PathVariable @Pattern(regexp = StockController.CODE_PATTERN) code: String,
        @Parameter(description = "사업연도 (결산이 끝나는 해)", example = "2024")
        @PathVariable @Min(2015) @Max(2100) fiscalYear: Int,
        @Parameter(description = "Q1 1분기, H1 반기, Q3 3분기, ANNUAL 사업보고서")
        @PathVariable reportCode: ReportCode,
        @Parameter(description = "기준일 (그날까지 공시된 버전). 없으면 최신")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) asOf: LocalDate?,
    ): FinancialStatementResponse {
        val stockCode = code.uppercase()
        val (period, lines) = financials.findStatement(companyId(stockCode), fiscalYear, reportCode, asOf)
            ?: throw ResponseStatusException(HttpStatus.NOT_FOUND, "재무제표가 없습니다: $stockCode $fiscalYear $reportCode")
        return FinancialStatementResponse(code = stockCode, period = period, lines = lines)
    }

    private fun companyId(code: String): Int = queries.findCompanyId(code)
        ?: throw ResponseStatusException(HttpStatus.NOT_FOUND, "종목 또는 연결된 회사를 찾을 수 없습니다: $code")
}
