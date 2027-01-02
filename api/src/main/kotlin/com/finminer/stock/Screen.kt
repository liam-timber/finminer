package com.finminer.stock

import io.swagger.v3.oas.annotations.Operation
import io.swagger.v3.oas.annotations.Parameter
import io.swagger.v3.oas.annotations.tags.Tag
import jakarta.validation.constraints.Max
import jakarta.validation.constraints.Min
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
import java.math.RoundingMode
import java.time.LocalDate

/*
 * 종목 거르기 (#199). 결과는 저장하지 않고 조회 때 계산한다 (원천: 지수 일봉 #26, 수정주가 #159, 일봉 #14).
 * - 장 마감 기준. 종목 등락률 = 수정 종가 비율 (분할·감자일도 실제 등락), 지수 등락률 = 지수 종가 비율
 * - 종목마다 그 종목이 속한 시장의 대표 지수(market_index.market)와 비교
 * - 소속 시장: 그날 금융위 주식시세(daily_price_fsc, 2020-01-02부터, 하루 이상 늦게 올라옴)에 있으면 그 값, 없으면 현재 소속
 */

data class IndexMove(
    val market: Market,
    /** LS 업종 코드 (001 코스피, 301 코스닥) */
    val indexCode: String,
    val indexName: String,
    val close: BigDecimal,
    /** 전 거래일 대비 등락률 (소수, -0.0116 = -1.16%) */
    val changeRate: BigDecimal,
)

data class OutperformStock(
    val code: String,
    val name: String,
    /** 그날의 소속 시장 (비교한 지수) */
    val market: Market,
    val stockType: StockType,
    /** 원주가 종가 */
    val close: Int,
    /** 전 거래일 대비 등락률 (수정주가 기준, 소수) */
    val changeRate: BigDecimal,
    /** 지수 대비 초과 등락률 = 종목 - 지수 (소수) */
    val excessRate: BigDecimal,
    /** 거래대금 (원). LS 일봉 백만 원 단위를 원으로 바꾼 값 */
    val tradingValue: Long?,
)

data class OutperformResponse(
    val date: LocalDate,
    /** 비교에 쓴 전 거래일 */
    val previousDate: LocalDate,
    /** 요청한 시장의 지수 등락. 지수가 내리지 않은 시장의 종목은 결과에 없다 */
    val indexes: List<IndexMove>,
    /** 초과 등락률 큰 순 */
    val stocks: List<OutperformStock>,
)

@Repository
class ScreenQueryRepository(private val jdbc: JdbcClient) {

    /** 지수와 수정주가가 모두 있는 가장 최근 거래일 */
    fun latestDate(): LocalDate? = jdbc.sql(
        """
        SELECT max(d.trade_date) FROM index_daily d JOIN market_index m ON m.id = d.index_id
        WHERE m.market IS NOT NULL AND EXISTS (SELECT 1 FROM daily_price_adjusted a WHERE a.trade_date = d.trade_date)
        """.trimIndent(),
    ).query(LocalDate::class.java).optional().orElse(null)

    /** 그날 시장 대표 지수의 등락과 전 거래일 */
    fun indexMoves(date: LocalDate, markets: List<Market>): List<Pair<IndexMove, LocalDate>> = jdbc.sql(
        """
        SELECT m.market, m.code, m.name, d.close_value, d.close_value / p.close_value - 1 AS r, p.trade_date AS prev
        FROM market_index m
        JOIN index_daily d ON d.index_id = m.id AND d.trade_date = :date
        CROSS JOIN LATERAL (
            SELECT q.close_value, q.trade_date FROM index_daily q
            WHERE q.index_id = m.id AND q.trade_date < :date ORDER BY q.trade_date DESC LIMIT 1
        ) p
        WHERE m.market IN (:markets)
        ORDER BY m.market
        """.trimIndent(),
    ).param("date", date).param("markets", markets.map { it.name }).query { rs, _ ->
        IndexMove(
            market = Market.valueOf(rs.getString("market")),
            indexCode = rs.getString("code"),
            indexName = rs.getString("name"),
            close = rs.getBigDecimal("close_value"),
            changeRate = rs.getBigDecimal("r").setScale(RATE_SCALE, RoundingMode.HALF_UP),
        ) to rs.getObject("prev", LocalDate::class.java)
    }.list()

    /** 그날 오른 종목 (거래량 있음, 전 거래일에도 수정주가가 있음), 시장별 */
    fun risers(date: LocalDate, previous: LocalDate, markets: List<Market>, minTradingValue: Long?,
               excludePreferred: Boolean): List<Riser> = jdbc.sql(
        """
        SELECT s.stock_code, s.name, s.stock_type, mk.market, p.close_price, p.trading_value_mil,
               a.adj_close / prev.adj_close - 1 AS r
        FROM daily_price_adjusted a
        JOIN stock s ON s.id = a.stock_id
        JOIN daily_price p ON p.stock_id = a.stock_id AND p.trade_date = a.trade_date
        JOIN daily_price_adjusted prev ON prev.stock_id = a.stock_id AND prev.trade_date = :previous
        LEFT JOIN daily_price_fsc f ON f.isin = s.isin AND f.trade_date = a.trade_date
        CROSS JOIN LATERAL (SELECT COALESCE(f.market, s.market) AS market) mk
        WHERE a.trade_date = :date AND p.volume > 0 AND prev.adj_close > 0
          AND a.adj_close > prev.adj_close
          AND mk.market IN (:markets)
          AND (:excludePreferred = false OR s.stock_type <> 'PREFERRED')
          AND (CAST(:minValue AS bigint) IS NULL OR p.trading_value_mil * 1000000 >= CAST(:minValue AS bigint))
        """.trimIndent(),
    ).param("date", date).param("previous", previous).param("markets", markets.map { it.name })
        .param("excludePreferred", excludePreferred).param("minValue", minTradingValue)
        .query { rs, _ ->
            Riser(
                code = rs.getString("stock_code"),
                name = rs.getString("name"),
                stockType = StockType.valueOf(rs.getString("stock_type")),
                market = Market.valueOf(rs.getString("market")),
                close = rs.getInt("close_price"),
                tradingValueMil = rs.getObject("trading_value_mil") as? Long,
                changeRate = rs.getBigDecimal("r"),
            )
        }.list()

    data class Riser(
        val code: String,
        val name: String,
        val stockType: StockType,
        val market: Market,
        val close: Int,
        val tradingValueMil: Long?,
        val changeRate: BigDecimal,
    )

    companion object {
        const val RATE_SCALE = 6
    }
}

@Tag(name = "종목 거르기")
@RestController
@RequestMapping("/api/screens")
class ScreenController(private val screens: ScreenQueryRepository) {

    @Operation(
        summary = "지수보다 강한 종목",
        description = "지수가 내린 날 오른 종목을, 지수보다 많이 오른 순서로 (장 마감 기준, #199). " +
            "종목마다 그날 속한 시장의 대표 지수(코스피 종합·코스닥 종합)와 비교한다. 지수가 내리지 않은 시장의 종목은 없다. " +
            "등락률은 수정주가 기준(분할·감자일도 실제 등락)이고 소수(0.0185 = 1.85%). 거래정지(거래량 0) 종목과 " +
            "전 거래일 수정주가가 없는 종목(신규 상장 첫날 등)은 뺀다. 소속 시장은 2020년 이후 그날의 시장 구분, " +
            "그 전은 현재 소속. 수집기가 매일 저녁(20:40 수정주가 계산 뒤) 만든 값이라 그 전에는 최근 거래일이 전날일 수 있다.",
    )
    @GetMapping("/outperform")
    fun outperform(
        @Parameter(description = "거래일 (기본: 지수와 수정주가가 있는 최근 거래일)", example = "2026-12-30")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) date: LocalDate?,
        @Parameter(description = "시장 (기본: KOSPI·KOSDAQ 둘 다). 여러 개는 market=KOSPI&market=KOSDAQ")
        @RequestParam(required = false) market: List<Market>?,
        @Parameter(description = "최소 거래대금 (원, 선택). 예: 1000000000 = 10억 원")
        @RequestParam(required = false) @Min(0) minTradingValue: Long?,
        @Parameter(description = "true면 우선주 제외")
        @RequestParam(defaultValue = "false") excludePreferred: Boolean,
        @Parameter(description = "최대 개수 (1~200)")
        @RequestParam(defaultValue = "50") @Min(1) @Max(200) limit: Int,
    ): OutperformResponse {
        val markets = market?.distinct()?.takeIf { it.isNotEmpty() } ?: Market.entries
        val day = date ?: screens.latestDate()
            ?: throw ResponseStatusException(HttpStatus.NOT_FOUND, "지수·수정주가 자료가 아직 없습니다")
        val moves = screens.indexMoves(day, markets)
        if (moves.isEmpty()) {
            throw ResponseStatusException(HttpStatus.NOT_FOUND, "$day 지수 자료가 없습니다 (휴장일이거나 아직 수집 전)")
        }
        val previous = moves.map { it.second }.max()
        val falling = moves.map { it.first }.filter { it.changeRate.signum() < 0 }.associateBy { it.market }
        val stocks = if (falling.isEmpty()) {
            emptyList()
        } else {
            screens.risers(day, previous, falling.keys.toList(), minTradingValue, excludePreferred)
                .map { r ->
                    val excess = r.changeRate - falling.getValue(r.market).changeRate
                    OutperformStock(
                        code = r.code, name = r.name, market = r.market, stockType = r.stockType, close = r.close,
                        changeRate = r.changeRate.setScale(ScreenQueryRepository.RATE_SCALE, RoundingMode.HALF_UP),
                        excessRate = excess.setScale(ScreenQueryRepository.RATE_SCALE, RoundingMode.HALF_UP),
                        tradingValue = r.tradingValueMil?.let { it * 1_000_000 },
                    )
                }
                .sortedWith(compareByDescending<OutperformStock> { it.excessRate }.thenBy { it.code })
                .take(limit)
        }
        return OutperformResponse(date = day, previousDate = previous, indexes = moves.map { it.first }, stocks = stocks)
    }
}
