package com.finminer.ranking

import com.finminer.stock.Market
import com.finminer.stock.StockType
import io.swagger.v3.oas.annotations.Operation
import io.swagger.v3.oas.annotations.Parameter
import io.swagger.v3.oas.annotations.tags.Tag
import jakarta.validation.constraints.Max
import jakarta.validation.constraints.Min
import org.springframework.format.annotation.DateTimeFormat
import org.springframework.jdbc.core.simple.JdbcClient
import org.springframework.stereotype.Repository
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController
import java.math.BigDecimal
import java.math.RoundingMode
import java.time.LocalDate

/**
 * 날짜별 투자자 순매수 순위 (#107). 원천 `daily_investor_flow` (LS t1717, KRX).
 *
 * - 기본 정렬은 **금액**: 주 수로 줄 세우면 저가주가 위로 몰린다 (1,000원 × 100만 주 = 100만 원 × 1,000주).
 *   금액 = 순매수량 × LS 투자자별 단가(`_price`). LS가 주는 단가로 곱한 **추정치**라 이름에 estimate를 붙인다.
 * - 기관 = 세부 7개. 금액도 세부마다 (순매수량 × 단가)를 더한다. LS 기관계는 2018-11 이전에 국가가 섞여 쓰지 않는다 (#89).
 * - 그날 수급이 없는 종목은 순위에 넣지 않는다 (0으로 채우지 않음).
 * - 투자자·정렬은 enum의 고정 SQL 조각으로만 쿼리에 들어간다 (사용자 입력이 SQL에 그대로 들어가지 않음).
 */
enum class Investor(val netVolumeSql: String, val netValueSql: String) {
    FOREIGN("f.foreign_total_net", "f.foreign_total_net * coalesce(f.foreign_total_price, 0)"),
    INDIVIDUAL("f.individual_net", "f.individual_net * coalesce(f.individual_price, 0)"),
    OTHER_CORPORATION("f.other_corporation_net", "f.other_corporation_net * coalesce(f.other_corporation_price, 0)"),
    INSTITUTION(
        INSTITUTION_PARTS.joinToString(" + ") { "f.${it}_net" },
        INSTITUTION_PARTS.joinToString(" + ") { "f.${it}_net * coalesce(f.${it}_price, 0)" },
    ),
}

/** 기관 세부 7개 (daily_investor_flow 컬럼 접두어) */
private val INSTITUTION_PARTS = listOf(
    "financial_investment", "insurance", "investment_trust", "private_equity", "bank", "other_financial", "pension_fund",
)

enum class Side { BUY, SELL }

enum class RankingMetric { VALUE, VOLUME }

data class InvestorFlowRankItem(
    val rank: Int,
    val code: String,
    val name: String,
    val market: Market,
    val stockType: StockType,
    val close: Int,
    /** 전일 대비 등락률 %. 전일 종가가 없으면 null */
    val changeRate: BigDecimal?,
    /** 순매수량(주), 매도 우위면 음수 */
    val netVolume: Long,
    /** 순매수 금액 추정(백만 원) = 순매수량 × LS 투자자별 단가 */
    val netValueEstimateMil: Long,
    /** 그날 거래량 대비 순매수량 비중 %. 거래량이 0이면 null */
    val volumeSharePct: BigDecimal?,
)

data class InvestorFlowRankingResponse(
    /** 순위 기준일. 수급 데이터가 없는 날이면 items가 비어 있다 */
    val date: LocalDate?,
    val investor: Investor,
    val side: Side,
    val metric: RankingMetric,
    /** null = 전체 */
    val market: Market?,
    val items: List<InvestorFlowRankItem>,
)

@Repository
class InvestorFlowRankingRepository(private val jdbc: JdbcClient) {

    fun latestFlowDate(): LocalDate? =
        jdbc.sql("SELECT max(trade_date) FROM daily_investor_flow").query(LocalDate::class.java).optional().orElse(null)

    /** 쿼리 1번: 그날 전 종목 수급을 정렬해 상위 limit개만 남긴 뒤, 그 종목들만 전일 종가를 붙인다. */
    fun rank(date: LocalDate, investor: Investor, side: Side, metric: RankingMetric, market: Market?, limit: Int)
        : List<InvestorFlowRankItem> {
        val orderExpr = when (metric) {
            RankingMetric.VALUE -> "net_value"
            RankingMetric.VOLUME -> "net_volume"
        }
        val direction = if (side == Side.BUY) "DESC" else "ASC"
        val sideFilter = if (side == Side.BUY) "$orderExpr > 0" else "$orderExpr < 0"
        val marketFilter = if (market != null) "AND s.market = :market" else ""
        val sql = """
            WITH ranked AS (
                SELECT f.stock_id, s.stock_code, s.name, s.market, s.stock_type,
                       p.close_price, p.volume,
                       (${investor.netVolumeSql}) AS net_volume,
                       (${investor.netValueSql}) AS net_value
                FROM daily_investor_flow f
                JOIN stock s ON s.id = f.stock_id
                JOIN daily_price p ON p.stock_id = f.stock_id AND p.trade_date = f.trade_date
                WHERE f.trade_date = :date $marketFilter
            ), top AS (
                SELECT * FROM ranked WHERE $sideFilter
                ORDER BY $orderExpr $direction, stock_code
                LIMIT :limit
            )
            SELECT t.*, prev.close_price AS prev_close
            FROM top t
            LEFT JOIN LATERAL (
                SELECT pp.close_price FROM daily_price pp
                WHERE pp.stock_id = t.stock_id AND pp.trade_date < :date
                ORDER BY pp.trade_date DESC LIMIT 1
            ) prev ON true
            ORDER BY $orderExpr $direction, stock_code
        """.trimIndent()
        var spec = jdbc.sql(sql).param("date", date).param("limit", limit)
        if (market != null) spec = spec.param("market", market.name)
        var rank = 0
        return spec.query { rs, _ ->
            val close = rs.getInt("close_price")
            val prevClose = rs.getObject("prev_close") as Int?
            val volume = rs.getObject("volume") as Long?
            val netVolume = rs.getLong("net_volume")
            InvestorFlowRankItem(
                rank = ++rank,
                code = rs.getString("stock_code"),
                name = rs.getString("name"),
                market = Market.valueOf(rs.getString("market")),
                stockType = StockType.valueOf(rs.getString("stock_type")),
                close = close,
                changeRate = prevClose?.takeIf { it != 0 }?.let {
                    BigDecimal(close - it).multiply(BigDecimal(100)).divide(BigDecimal(it), 2, RoundingMode.HALF_UP)
                },
                netVolume = netVolume,
                netValueEstimateMil = BigDecimal(rs.getLong("net_value"))
                    .divide(BigDecimal(1_000_000), 0, RoundingMode.HALF_UP).toLong(),
                volumeSharePct = volume?.takeIf { it > 0 }?.let {
                    BigDecimal(netVolume).multiply(BigDecimal(100)).divide(BigDecimal(it), 2, RoundingMode.HALF_UP)
                },
            )
        }.list()
    }
}

@Tag(name = "순위")
@RestController
@RequestMapping("/api/rankings")
class RankingController(private val repo: InvestorFlowRankingRepository) {

    @Operation(
        summary = "투자자 순매수 순위",
        description = "그날 투자자별 순매수(또는 순매도) 상위 종목. 기본 정렬은 금액(순매수량 × LS 투자자별 단가, 추정치). " +
            "주 수로 정렬하면 저가주가 위로 몰린다. 기관은 세부 7개 합. date가 없으면 수급 데이터가 있는 최근 거래일.",
    )
    @GetMapping("/investor-flow")
    fun investorFlow(
        @Parameter(description = "기준일 (기본: 수급 데이터가 있는 최근 거래일)", example = "2026-12-22")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) date: LocalDate?,
        @RequestParam(defaultValue = "FOREIGN") investor: Investor,
        @RequestParam(defaultValue = "BUY") side: Side,
        @RequestParam(defaultValue = "VALUE") metric: RankingMetric,
        @Parameter(description = "시장 (없으면 전체)")
        @RequestParam(required = false) market: Market?,
        @Parameter(description = "개수 (1~100)")
        @RequestParam(defaultValue = "20") @Min(1) @Max(100) limit: Int,
    ): InvestorFlowRankingResponse {
        val day = date ?: repo.latestFlowDate()
        val items = day?.let { repo.rank(it, investor, side, metric, market, limit) } ?: emptyList()
        return InvestorFlowRankingResponse(day, investor, side, metric, market, items)
    }
}
