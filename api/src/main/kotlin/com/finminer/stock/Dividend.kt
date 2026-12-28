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
    /** 주당 배당: 현금은 원, 주식은 주당 교부 주식 수 (unit) */
    val perShare: BigDecimal,
    val unit: DividendUnit,
)

data class FiscalYearDividend(
    val fiscalYear: Int,
    /** 그 결산 연도 현금배당 합계 (원/주). 결산·중간·분기 합 */
    val cashPerShare: BigDecimal,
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
    val perShare: BigDecimal,
    val unit: DividendUnit,
)

data class DividendScheduleResponse(
    val from: LocalDate,
    val to: LocalDate,
    /** 배당락일 오름차순, 같은 날은 종목코드 순 */
    val items: List<DividendScheduleItem>,
)

@Repository
class DividendQueryRepository(private val jdbc: JdbcClient) {

    fun findByStock(stockId: Int, from: LocalDate?, to: LocalDate?): List<Dividend> = jdbc.sql(
        """
        SELECT record_date, ex_dividend_date, payment_date, fiscal_year, dividend_kind, dividend_type, dividend_per_share
        FROM dividend
        WHERE stock_id = :id
          AND (CAST(:from AS date) IS NULL OR record_date >= :from)
          AND (CAST(:to AS date) IS NULL OR record_date <= :to)
        ORDER BY record_date, dividend_type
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
            perShare = plainDecimal(rs.getBigDecimal("dividend_per_share")),
            unit = unitOf(type),
        )
    }.list()

    private fun dividend(rs: ResultSet): Dividend {
        val type = DividendType.valueOf(rs.getString("dividend_type"))
        return Dividend(
            recordDate = rs.getObject("record_date", LocalDate::class.java),
            exDividendDate = rs.getObject("ex_dividend_date", LocalDate::class.java),
            paymentDate = rs.getObject("payment_date", LocalDate::class.java),
            fiscalYear = rs.getInt("fiscal_year"),
            kind = DividendKind.valueOf(rs.getString("dividend_kind")),
            type = type,
            perShare = plainDecimal(rs.getBigDecimal("dividend_per_share")),
            unit = unitOf(type),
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
                    cashCount = cash.size,
                    stockPerShare = stock.takeIf { it.isNotEmpty() }
                        ?.let { s -> plainDecimal(s.fold(BigDecimal.ZERO) { acc, d -> acc + d.perShare }) },
                )
            }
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
            "이미 정해진 배당만 있다: 결산배당은 보통 결산 뒤 이사회에서 정해져 기준일이 지나야 출처에 올라오므로, " +
            "**목록에 없다고 배당이 없다는 뜻이 아니다**. 미래 배당락일은 예상 달력(주말·고정 휴장·공휴일 반영, 임시공휴일은 발표 뒤)으로 계산한 값이다. " +
            "현금은 원(KRW), 주식배당은 주당 교부 주식 수(SHARES). 결산·중간·분기 구분은 추정. " +
            "출처: 공공데이터포털 금융위원회_주식배당정보 (공공누리 제2유형).",
    )
    @GetMapping("/dividends")
    fun schedule(
        @Parameter(description = "시작일 (기본: 오늘)", example = "2026-12-28")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) from: LocalDate?,
        @Parameter(description = "끝 날짜 (기본: 시작일 + 30일)", example = "2027-01-27")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) to: LocalDate?,
    ): DividendScheduleResponse {
        val start = from ?: LocalDate.now(clock)
        val end = to ?: start.plusDays(DEFAULT_DAYS)
        if (start.isAfter(end)) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "from($start)이 to($end)보다 늦습니다")
        }
        if (ChronoUnit.DAYS.between(start, end) + 1 > MAX_DAYS) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "기간은 최대 $MAX_DAYS 일입니다")
        }
        return DividendScheduleResponse(from = start, to = end, items = dividends.findSchedule(start, end))
    }

    companion object {
        const val DEFAULT_DAYS = 30L

        /** 연말 배당락일 하루에 1,000건이 넘을 수 있어 기간을 짧게 둔다 */
        const val MAX_DAYS = 92L
    }
}
