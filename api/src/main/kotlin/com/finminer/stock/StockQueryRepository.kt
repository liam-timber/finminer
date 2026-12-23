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

    /**
     * 종목코드로 상세. 코드가 재사용됐으면 상장 중인 종목, 없으면 가장 최근에 폐지된 종목.
     * 쿼리 2번 (종목 1, 최근 일봉 2개).
     */
    fun findDetail(code: String): StockDetail? {
        val stock = jdbc.sql(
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
        }.optional().orElse(null) ?: return null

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
