package com.finminer.stock

import org.springframework.jdbc.core.simple.JdbcClient
import org.springframework.stereotype.Repository
import java.math.BigDecimal
import java.math.RoundingMode
import java.sql.ResultSet

/**
 * 종목 조회 (읽기 전용). 응답은 DTO로 바로 만든다. 엔티티를 거치지 않아 N+1이 생기지 않는다.
 * 쓰기는 수집기(collector/)만 한다.
 */
@Repository
class StockQueryRepository(private val jdbc: JdbcClient) {

    private data class StockRow(
        val id: Int,
        val code: String,
        val isin: String,
        val name: String,
        val market: Market,
        val stockType: StockType,
        val listedDate: java.time.LocalDate?,
        val delistedDate: java.time.LocalDate?,
    )

    private data class Bar(
        val date: java.time.LocalDate,
        val open: Int?,
        val high: Int?,
        val low: Int?,
        val close: Int,
        val volume: Long?,
        val tradingValueMil: Long?,
    )

    /** 종목코드 → 종목 1개. 코드가 재사용됐으면 상장 중인 종목, 없으면 가장 최근에 폐지된 종목. */
    private fun findStock(code: String): StockRow? = jdbc.sql(
        """
        SELECT id, stock_code, isin, name, market, stock_type, listed_date, delisted_date
        FROM stock WHERE stock_code = :code
        ORDER BY (delisted_date IS NULL) DESC, delisted_date DESC NULLS FIRST, id DESC
        LIMIT 1
        """.trimIndent(),
    ).param("code", code).query { rs, _ ->
        StockRow(
            id = rs.getInt("id"),
            code = rs.getString("stock_code"),
            isin = rs.getString("isin"),
            name = rs.getString("name"),
            market = Market.valueOf(rs.getString("market")),
            stockType = StockType.valueOf(rs.getString("stock_type")),
            listedDate = rs.getObject("listed_date", java.time.LocalDate::class.java),
            delistedDate = rs.getObject("delisted_date", java.time.LocalDate::class.java),
        )
    }.optional().orElse(null)

    /** 종목코드 → stock.id (상세와 같은 규칙: 상장 중 우선). 다른 조회(수급 등)가 쓴다. */
    fun findStockId(code: String): Int? = findStock(code)?.id

    /** 종목코드 → 회사(company.id, 재무 #181). 회사가 연결되지 않은 종목이면 null */
    fun findCompanyId(code: String): Int? = findStock(code)?.id?.let { id ->
        jdbc.sql("SELECT company_id FROM stock WHERE id = :id").param("id", id).query { rs, _ -> rs.getObject(1) as Int? }
            .optional().orElse(null)
    }

    /** 종목코드로 상세. 쿼리 2번 (종목 1, 최근 일봉 2개). */
    fun findDetail(code: String): StockDetail? {
        val stock = findStock(code) ?: return null

        val bars = jdbc.sql(
            """
            SELECT trade_date, open_price, high_price, low_price, close_price, volume, trading_value_mil
            FROM daily_price WHERE stock_id = :id
            ORDER BY trade_date DESC LIMIT 2
            """.trimIndent(),
        ).param("id", stock.id).query { rs, _ -> bar(rs) }.list()

        return StockDetail(
            code = stock.code,
            isin = stock.isin,
            name = stock.name,
            market = stock.market,
            stockType = stock.stockType,
            listedDate = stock.listedDate,
            delistedDate = stock.delistedDate,
            latest = bars.firstOrNull()?.let { latest -> latestPrice(latest, bars.getOrNull(1)) },
        )
    }

    data class DailyBarsResult(
        val stockId: Int, val from: java.time.LocalDate, val to: java.time.LocalDate, val bars: List<DailyBar>,
    )

    /**
     * 원주가 일봉, 날짜 오름차순 (#22). 종목이 없으면 null. 수정주가는 PriceAdjustment가 이 결과에 곱한다 (#20).
     * to가 없으면 그 종목의 최근 거래일, from이 없으면 to의 1년 전.
     * maxBars보다 많으면 maxBars + 1개를 돌려준다 (호출하는 쪽이 기간이 너무 긴지 판단).
     * 쿼리: 종목 1 + (to 없으면 최근 거래일 1) + 일봉 1.
     */
    fun findDailyBars(
        code: String, from: java.time.LocalDate?, to: java.time.LocalDate?, maxBars: Int,
    ): DailyBarsResult? {
        val stock = findStock(code) ?: return null
        val end = to ?: jdbc.sql("SELECT max(trade_date) FROM daily_price WHERE stock_id = :id")
            .param("id", stock.id).query(java.time.LocalDate::class.java).optional().orElse(null)
            ?: java.time.LocalDate.now()
        val start = from ?: end.minusYears(1)
        if (start.isAfter(end)) return DailyBarsResult(stock.id, start, end, emptyList())
        val bars = jdbc.sql(
            """
            SELECT trade_date, open_price, high_price, low_price, close_price, volume
            FROM daily_price
            WHERE stock_id = :id AND trade_date BETWEEN :from AND :to
            ORDER BY trade_date
            LIMIT :limit
            """.trimIndent(),
        ).param("id", stock.id).param("from", start).param("to", end).param("limit", maxBars + 1)
            .query { rs, _ ->
                DailyBar(
                    time = rs.getObject("trade_date", java.time.LocalDate::class.java),
                    open = (rs.getObject("open_price") as Int?)?.toBigDecimal(),
                    high = (rs.getObject("high_price") as Int?)?.toBigDecimal(),
                    low = (rs.getObject("low_price") as Int?)?.toBigDecimal(),
                    close = rs.getInt("close_price").toBigDecimal(),
                    volume = rs.getObject("volume") as Long?,
                )
            }.list()
        return DailyBarsResult(stock.id, start, end, bars)
    }

    /**
     * 수정주가·총수익 (#159). 수집기 calc.price_adjusted가 만든 daily_price_adjusted를 읽는다 (계산은 수집기 한 곳).
     * 가격은 소수 둘째 자리로 반올림해 응답한다 (테이블은 넷째 자리). limit보다 많으면 limit + 1개.
     */
    fun findAdjustedBars(stockId: Int, from: java.time.LocalDate, to: java.time.LocalDate, limit: Int): List<DailyBar> =
        jdbc.sql(
            """
            SELECT trade_date, adj_open, adj_high, adj_low, adj_close, adj_volume, daily_return, total_return_index
            FROM daily_price_adjusted
            WHERE stock_id = :id AND trade_date BETWEEN :from AND :to
            ORDER BY trade_date
            LIMIT :limit
            """.trimIndent(),
        ).param("id", stockId).param("from", from).param("to", to).param("limit", limit + 1)
            .query { rs, _ ->
                fun price(name: String) = rs.getBigDecimal(name)?.setScale(2, RoundingMode.HALF_UP)
                DailyBar(
                    time = rs.getObject("trade_date", java.time.LocalDate::class.java),
                    open = price("adj_open"),
                    high = price("adj_high"),
                    low = price("adj_low"),
                    close = price("adj_close")!!,
                    volume = rs.getObject("adj_volume") as Long?,
                    dailyReturn = rs.getBigDecimal("daily_return")?.let(::plainDecimal),
                    totalReturnIndex = rs.getBigDecimal("total_return_index")?.let(::plainDecimal),
                )
            }.list()

    private fun bar(rs: ResultSet) = Bar(
        date = rs.getObject("trade_date", java.time.LocalDate::class.java),
        open = rs.getObject("open_price") as Int?,
        high = rs.getObject("high_price") as Int?,
        low = rs.getObject("low_price") as Int?,
        close = rs.getInt("close_price"),
        volume = rs.getObject("volume") as Long?,
        tradingValueMil = rs.getObject("trading_value_mil") as Long?,
    )

    private fun latestPrice(latest: Bar, previous: Bar?): LatestPrice {
        val change = previous?.let { latest.close - it.close }
        val changeRate = previous?.takeIf { it.close != 0 }?.let {
            BigDecimal(latest.close - it.close).multiply(BigDecimal(100))
                .divide(BigDecimal(it.close), 2, RoundingMode.HALF_UP)
        }
        return LatestPrice(
            date = latest.date,
            open = latest.open,
            high = latest.high,
            low = latest.low,
            close = latest.close,
            previousClose = previous?.close,
            change = change,
            changeRate = changeRate,
            volume = latest.volume,
            tradingValueMil = latest.tradingValueMil,
        )
    }
}
