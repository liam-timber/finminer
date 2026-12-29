package com.finminer.stock

import io.swagger.v3.oas.annotations.Operation
import io.swagger.v3.oas.annotations.Parameter
import io.swagger.v3.oas.annotations.tags.Tag
import org.springframework.format.annotation.DateTimeFormat
import org.springframework.http.HttpStatus
import org.springframework.jdbc.core.simple.JdbcClient
import org.springframework.stereotype.Repository
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController
import org.springframework.web.server.ResponseStatusException
import java.math.BigDecimal
import java.sql.ResultSet
import java.time.Clock
import java.time.LocalDate
import java.time.ZoneId
import java.time.temporal.ChronoUnit

/*
 * 배당 조회 (#147). 원천은 수집기 datagokr.dividend (#18, 공공데이터포털 금융위원회_주식배당정보).
 *
 * 데이터 주의 (명세에도 적는다):
 * - 현금배당은 출처에 금액이 있는 행만 있다. 금액 없이 배당률만 있던 옛 행(대부분 2001년 이전)은 비어 있다.
 * - 결산·중간·분기(kind)와 결산 연도는 결산월과 기준일로 추정한 값이다.
 * - 공시 시점(배당결정 공시)이 아직 없다. 결산배당은 보통 결산 뒤에 정해지므로, 배당 일정에 없다고 배당이 없다는 뜻이 아니다.
 * - 출처 이용 조건은 공공누리 제2유형(상업적 이용 금지). 본인만 쓰는 서비스 전제.
 */

/** DB CHECK 제약(chk_dividend_kind)과 같은 값. 결산·중간·분기 (추정) */
enum class DividendKind { ANNUAL, INTERIM, QUARTERLY }

/** DB CHECK 제약(chk_dividend_type)과 같은 값 */
enum class DividendType { CASH, STOCK }

/** 주당 배당의 단위: 현금은 원, 주식배당은 주당 교부 주식 수 */
enum class DividendUnit { KRW, SHARES }

/** 배당 일정 항목의 상태 (#151) */
enum class DividendStatus {
    /** 출처에 있는 확정 배당 (dividend 테이블) */
    CONFIRMED,

    /** 과거 패턴으로 API가 계산한 예상. 저장하지 않는다. 금액 미정, 백테스트에 쓰지 않는다 */
    EXPECTED,
}

// ── 응답 DTO ─────────────────────────────────────────

data class Dividend(
    /** 배당 기준일 */
    val recordDate: LocalDate,
    /** 배당락일 = (기준일 이하 마지막 거래일)의 직전 거래일 (#145). 달력 밖이면 null */
    val exDividendDate: LocalDate?,
    /** 지급일 (현금) 또는 교부일 (주식). 출처에 없으면 null */
    val paymentDate: LocalDate?,
    /** 결산 연도 (결산이 끝나는 해, 추정) */
    val fiscalYear: Int,
    /** 결산·중간·분기 (추정) */
    val kind: DividendKind,
    val type: DividendType,
    /** 주당 배당: 현금은 원, 주식은 주당 교부 주식 수 (unit). 그 당시 1주 기준 원본 */
    val perShare: BigDecimal,
    val unit: DividendUnit,
    /**
     * 현금배당만: 지금 주식 기준 금액 = perShare × 배당락일의 수정 계수 (#174). 액면분할 전 배당도 지금 배당과 비교할 수 있다
     * (예: 삼성전자 2004 결산 5,000원 → 2018년 50:1 분할 뒤 기준 100원). 수정 계수가 아직 없으면 null. 주식배당은 null
     */
    val adjustedPerShare: BigDecimal? = null,
)

data class FiscalYearDividend(
    val fiscalYear: Int,
    /** 그 결산 연도 현금배당 합계 (원/주, 그 당시 1주 기준). 결산·중간·분기 합 */
    val cashPerShare: BigDecimal,
    /** 같은 합계를 지금 주식 기준으로 (#174). 그해 현금배당 중 하나라도 수정 계수가 없으면 null */
    val adjustedCashPerShare: BigDecimal? = null,
    /** 합계에 들어간 현금배당 수 (분기배당이면 보통 4) */
    val cashCount: Int,
    /** 그 결산 연도 주식배당 합계 (주당 교부 주식 수). 없으면 null */
    val stockPerShare: BigDecimal?,
)

data class DividendHistoryResponse(
    val code: String,
    /** 기준일 오름차순, 같은 날은 현금 → 주식 */
    val items: List<Dividend>,
    /** items를 결산 연도별로 더한 값, 연도 오름차순 */
    val yearly: List<FiscalYearDividend>,
)

data class DividendScheduleItem(
    val exDividendDate: LocalDate,
    val recordDate: LocalDate,
    val paymentDate: LocalDate?,
    val code: String,
    val name: String,
    val market: Market,
    val stockType: StockType,
    val kind: DividendKind,
    val type: DividendType,
    val status: DividendStatus,
    /** 주당 배당 (unit). EXPECTED면 null (금액 미정) */
    val perShare: BigDecimal?,
    /** EXPECTED만: 작년 같은 배당의 주당 금액 (참고값, 올해 금액이 아니다) */
    val previousPerShare: BigDecimal? = null,
    val unit: DividendUnit,
    /** EXPECTED만: 예상 근거 (예: 최근 3년 연속 12월 말 결산배당) */
    val basis: String? = null,
)

data class DividendScheduleResponse(
    val from: LocalDate,
    val to: LocalDate,
    /** 확정(CONFIRMED) 먼저, 예상(EXPECTED) 뒤 (#153). 각각 배당락일 → 종목코드 → 기준일 → 유형 순 */
    val items: List<DividendScheduleItem>,
)

@Repository
class DividendQueryRepository(private val jdbc: JdbcClient) {

    /**
     * 수정 배당금(#174)의 계수는 배당락일, 그 종목이 그날 거래하지 않았으면 다음 거래일의 adjust_factor
     * (총수익 계산 calc.price_adjusted가 배당을 반영하는 날과 같다). 종목당 배당은 수백 건 이하라 LATERAL로 충분
     */
    fun findByStock(stockId: Int, from: LocalDate?, to: LocalDate?): List<Dividend> = jdbc.sql(
        """
        SELECT d.record_date, d.ex_dividend_date, d.payment_date, d.fiscal_year, d.dividend_kind, d.dividend_type,
               d.dividend_per_share, f.adjust_factor
        FROM dividend d
        LEFT JOIN LATERAL (
            SELECT a.adjust_factor FROM daily_price_adjusted a
            WHERE a.stock_id = d.stock_id AND d.dividend_type = 'CASH' AND a.trade_date >= d.ex_dividend_date
            ORDER BY a.trade_date LIMIT 1
        ) f ON true
        WHERE d.stock_id = :id
          AND (CAST(:from AS date) IS NULL OR d.record_date >= :from)
          AND (CAST(:to AS date) IS NULL OR d.record_date <= :to)
        ORDER BY d.record_date, d.dividend_type
        """.trimIndent(),
    ).param("id", stockId).param("from", from).param("to", to).query { rs, _ -> dividend(rs) }.list()

    /** 배당락일 기준 전 종목. dividend → stock을 한 번에 JOIN (종목마다 따로 묻지 않는다) */
    fun findSchedule(from: LocalDate, to: LocalDate): List<DividendScheduleItem> = jdbc.sql(
        """
        SELECT d.ex_dividend_date, d.record_date, d.payment_date, d.dividend_kind, d.dividend_type, d.dividend_per_share,
               s.stock_code, s.name, s.market, s.stock_type
        FROM dividend d JOIN stock s ON s.id = d.stock_id
        WHERE d.ex_dividend_date BETWEEN :from AND :to
        ORDER BY d.ex_dividend_date, s.stock_code, d.record_date, d.dividend_type
        """.trimIndent(),
    ).param("from", from).param("to", to).query { rs, _ ->
        val type = DividendType.valueOf(rs.getString("dividend_type"))
        DividendScheduleItem(
            exDividendDate = rs.getObject("ex_dividend_date", LocalDate::class.java),
            recordDate = rs.getObject("record_date", LocalDate::class.java),
            paymentDate = rs.getObject("payment_date", LocalDate::class.java),
            code = rs.getString("stock_code"),
            name = rs.getString("name"),
            market = Market.valueOf(rs.getString("market")),
            stockType = StockType.valueOf(rs.getString("stock_type")),
            kind = DividendKind.valueOf(rs.getString("dividend_kind")),
            type = type,
            status = DividendStatus.CONFIRMED,
            perShare = plainDecimal(rs.getBigDecimal("dividend_per_share")),
            unit = unitOf(type),
        )
    }.list()

    /** 예상 배당 계산용: 상장 중 종목의 since 이후 현금배당 (종목 정보 포함, 한 번에) */
    fun findCashHistory(since: LocalDate): List<ExpectedDividends.CashRow> = jdbc.sql(
        """
        SELECT d.stock_id, d.dividend_kind, d.record_date, d.dividend_per_share,
               s.stock_code, s.name, s.market, s.stock_type
        FROM dividend d JOIN stock s ON s.id = d.stock_id
        WHERE d.dividend_type = 'CASH' AND d.record_date >= :since AND s.delisted_date IS NULL
        """.trimIndent(),
    ).param("since", since).query { rs, _ ->
        ExpectedDividends.CashRow(
            stockId = rs.getInt("stock_id"),
            code = rs.getString("stock_code"),
            name = rs.getString("name"),
            market = Market.valueOf(rs.getString("market")),
            stockType = StockType.valueOf(rs.getString("stock_type")),
            kind = DividendKind.valueOf(rs.getString("dividend_kind")),
            recordDate = rs.getObject("record_date", LocalDate::class.java),
            perShare = rs.getBigDecimal("dividend_per_share"),
        )
    }.list()

    fun findOpenDays(from: LocalDate, to: LocalDate): List<LocalDate> = jdbc.sql(
        "SELECT trade_date FROM trading_calendar WHERE is_open AND trade_date BETWEEN :from AND :to ORDER BY trade_date",
    ).param("from", from).param("to", to).query { rs, _ -> rs.getObject(1, LocalDate::class.java) }.list()

    private fun dividend(rs: ResultSet): Dividend {
        val type = DividendType.valueOf(rs.getString("dividend_type"))
        val perShare = rs.getBigDecimal("dividend_per_share")
        val factor = rs.getBigDecimal("adjust_factor")
        return Dividend(
            recordDate = rs.getObject("record_date", LocalDate::class.java),
            exDividendDate = rs.getObject("ex_dividend_date", LocalDate::class.java),
            paymentDate = rs.getObject("payment_date", LocalDate::class.java),
            fiscalYear = rs.getInt("fiscal_year"),
            kind = DividendKind.valueOf(rs.getString("dividend_kind")),
            type = type,
            perShare = plainDecimal(perShare),
            unit = unitOf(type),
            adjustedPerShare = if (type == DividendType.CASH && factor != null) {
                plainDecimal(perShare.multiply(factor).setScale(2, java.math.RoundingMode.HALF_UP))
            } else {
                null
            },
        )
    }

    companion object {
        fun unitOf(type: DividendType) = if (type == DividendType.CASH) DividendUnit.KRW else DividendUnit.SHARES

        /** 결산 연도별 합계. 현금과 주식은 단위가 달라 따로 더한다 */
        fun yearly(items: List<Dividend>): List<FiscalYearDividend> = items.groupBy { it.fiscalYear }.toSortedMap()
            .map { (year, rows) ->
                val cash = rows.filter { it.type == DividendType.CASH }
                val stock = rows.filter { it.type == DividendType.STOCK }
                FiscalYearDividend(
                    fiscalYear = year,
                    cashPerShare = plainDecimal(cash.fold(BigDecimal.ZERO) { acc, d -> acc + d.perShare }),
                    adjustedCashPerShare = cash.takeIf { c -> c.isNotEmpty() && c.all { it.adjustedPerShare != null } }
                        ?.let { c -> plainDecimal(c.fold(BigDecimal.ZERO) { acc, d -> acc + d.adjustedPerShare!! }) },
                    cashCount = cash.size,
                    stockPerShare = stock.takeIf { it.isNotEmpty() }
                        ?.let { s -> plainDecimal(s.fold(BigDecimal.ZERO) { acc, d -> acc + d.perShare }) },
                )
            }
    }
}

/**
 * 예상 배당 (#151). 저장하지 않고 요청 때마다 확정 배당(dividend)의 패턴으로 계산한다.
 *
 * 규칙: 최근 [YEARS]개 연도 연속, 같은 종류(결산·중간·분기) 현금배당을 같은 달 말일 기준으로 준 상장 중 종목.
 * - 결산배당은 가장 최근 결산배당과 같은 달일 때만 예상한다 (#155). 기준일을 이듬해로 옮긴 회사(배당 절차 개선)는
 *   12월 말 결산배당을 예상하지 않는다
 * - 예상 기준일 근처([CONFIRMED_BEFORE_DAYS]일 전 ~ [CONFIRMED_AFTER_DAYS]일 뒤)에 같은 종류 확정 배당이 있으면 예상하지 않는다
 * - 배당락일은 거래일 달력으로 계산 (#145, 미래는 공휴일 반영 예상 달력 #149). 달력 밖이면 내지 않는다
 */
object ExpectedDividends {
    const val YEARS = 3
    const val CONFIRMED_BEFORE_DAYS = 15L
    const val CONFIRMED_AFTER_DAYS = 120L

    data class CashRow(
        val stockId: Int,
        val code: String,
        val name: String,
        val market: Market,
        val stockType: StockType,
        val kind: DividendKind,
        val recordDate: LocalDate,
        val perShare: BigDecimal,
    )

    private fun LocalDate.isMonthEnd() = dayOfMonth == lengthOfMonth()

    private fun kindName(kind: DividendKind) = when (kind) {
        DividendKind.ANNUAL -> "결산"
        DividendKind.INTERIM -> "중간"
        DividendKind.QUARTERLY -> "분기"
    }

    /** 기준일이 주어질 때 배당락일 = (기준일 이하 마지막 거래일)의 직전 거래일. 달력 밖이면 null */
    fun exDividendDate(openDays: List<LocalDate>, record: LocalDate): LocalDate? {
        if (openDays.isEmpty() || record.isAfter(openDays.last())) return null
        val settle = openDays.indexOfLast { !it.isAfter(record) }
        return if (settle >= 1) openDays[settle - 1] else null
    }

    /** 예상 기준일을 찾을 이력 시작일 (가장 이른 후보 연도의 YEARS년 전 1월 1일) */
    fun historySince(from: LocalDate): LocalDate = LocalDate.of(from.year - YEARS, 1, 1)

    fun compute(history: List<CashRow>, openDays: List<LocalDate>, from: LocalDate, to: LocalDate): List<DividendScheduleItem> {
        // 배당락일이 [from, to]면 기준일은 그 뒤 며칠 안 (주말·연휴). 넉넉히 to + 15일까지의 연도
        val years = from.year..to.plusDays(15).year
        val out = mutableListOf<DividendScheduleItem>()
        for (rows in history.groupBy { it.stockId }.values) {
            val latestAnnualMonth = rows.filter { it.kind == DividendKind.ANNUAL }.maxByOrNull { it.recordDate }?.recordDate?.monthValue
            val patterns = rows.filter { it.recordDate.isMonthEnd() }.groupBy { it.kind to it.recordDate.monthValue }
            for ((key, group) in patterns) {
                val (kind, month) = key
                if (kind == DividendKind.ANNUAL && month != latestAnnualMonth) continue
                val byYear = group.associateBy { it.recordDate.year }
                for (year in years) {
                    if ((1..YEARS).any { byYear[year - it] == null }) continue
                    val record = java.time.YearMonth.of(year, month).atEndOfMonth()
                    val confirmed = rows.any {
                        it.kind == kind && !it.recordDate.isBefore(record.minusDays(CONFIRMED_BEFORE_DAYS)) &&
                            !it.recordDate.isAfter(record.plusDays(CONFIRMED_AFTER_DAYS))
                    }
                    if (confirmed) continue
                    val ex = exDividendDate(openDays, record) ?: continue
                    if (ex.isBefore(from) || ex.isAfter(to)) continue
                    val last = byYear.getValue(year - 1)
                    out += DividendScheduleItem(
                        exDividendDate = ex, recordDate = record, paymentDate = null,
                        code = last.code, name = last.name, market = last.market, stockType = last.stockType,
                        kind = kind, type = DividendType.CASH, status = DividendStatus.EXPECTED,
                        perShare = null, previousPerShare = plainDecimal(last.perShare), unit = DividendUnit.KRW,
                        basis = "최근 ${YEARS}년 연속 ${month}월 말 ${kindName(kind)}배당",
                    )
                }
            }
        }
        return out
    }
}

/** 361.000000 → 361, 0.050000 → 0.05 (5E+1 같은 지수 표기가 되지 않게) */
fun plainDecimal(x: BigDecimal): BigDecimal = x.stripTrailingZeros().let { if (it.scale() < 0) it.setScale(0) else it }

/** 배당 일정 (#147). 사용자 웹의 "이번 주 배당락" 같은 화면용. */
@Tag(name = "시장")
@RestController
@RequestMapping("/api/market")
class DividendScheduleController(
    private val dividends: DividendQueryRepository,
    private val clock: Clock = Clock.system(ZoneId.of("Asia/Seoul")),
) {

    @Operation(
        summary = "배당 일정 (배당락일 기준)",
        description = "기간 안에 배당락일이 있는 배당, 전 종목. 기본은 오늘(KST)부터 $DEFAULT_DAYS 일, 최대 $MAX_DAYS 일. " +
            "status=CONFIRMED: 출처에 있는 확정 배당. status=EXPECTED: 금액이 아직 정해지지 않은 배당을 과거 패턴으로 추정 " +
            "(최근 3년 연속 같은 달 말일 기준 현금배당, 기준일을 옮긴 회사 제외, 확정되면 사라짐, 저장하지 않음). " +
            "EXPECTED는 perShare가 null이고 previousPerShare(작년 금액, 참고)와 basis(근거)가 있다. 백테스트에는 CONFIRMED만 쓸 것. " +
            "정렬: 확정을 먼저, 예상을 뒤에 (각각 배당락일 → 종목코드 순). " +
            "결산배당은 보통 기준일이 지나야 금액이 정해지므로 **목록에 없다고 배당이 없다는 뜻이 아니다**. 미래 배당락일은 예상 달력(주말·고정 휴장·공휴일 반영, 임시공휴일은 발표 뒤)으로 계산한 값이다. " +
            "현금은 원(KRW), 주식배당은 주당 교부 주식 수(SHARES). 결산·중간·분기 구분은 추정. " +
            "출처: 공공데이터포털 금융위원회_주식배당정보 (공공누리 제2유형).",
    )
    @GetMapping("/dividends")
    fun schedule(
        @Parameter(description = "시작일 (기본: 오늘)", example = "2026-12-28")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) from: LocalDate?,
        @Parameter(description = "끝 날짜 (기본: 시작일 + 30일)", example = "2027-01-27")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) to: LocalDate?,
        @Parameter(description = "상태로 거르기 (기본: 둘 다)")
        @RequestParam(required = false) status: DividendStatus?,
    ): DividendScheduleResponse {
        val start = from ?: LocalDate.now(clock)
        val end = to ?: start.plusDays(DEFAULT_DAYS)
        if (start.isAfter(end)) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "from($start)이 to($end)보다 늦습니다")
        }
        if (ChronoUnit.DAYS.between(start, end) + 1 > MAX_DAYS) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "기간은 최대 $MAX_DAYS 일입니다")
        }
        val confirmed = if (status == DividendStatus.EXPECTED) emptyList() else dividends.findSchedule(start, end)
        val expected = if (status == DividendStatus.CONFIRMED) emptyList() else ExpectedDividends.compute(
            dividends.findCashHistory(ExpectedDividends.historySince(start)),
            dividends.findOpenDays(start.minusDays(30), end.plusDays(30)),
            start, end,
        )
        val items = (confirmed + expected).sortedWith(
            // 확정(CONFIRMED)을 먼저, 예상(EXPECTED)을 뒤에 (#153). 그 안에서는 배당락일 → 종목코드 순
            compareBy({ it.status }, { it.exDividendDate }, { it.code }, { it.recordDate }, { it.type }),
        )
        return DividendScheduleResponse(from = start, to = end, items = items)
    }

    companion object {
        const val DEFAULT_DAYS = 30L

        /** 연말 배당락일 하루에 1,000건이 넘을 수 있어 기간을 짧게 둔다 */
        const val MAX_DAYS = 92L
    }
}
