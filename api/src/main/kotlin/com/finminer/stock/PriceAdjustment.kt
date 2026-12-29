package com.finminer.stock

import org.springframework.jdbc.core.simple.JdbcClient
import org.springframework.stereotype.Repository
import java.math.BigDecimal
import java.time.LocalDate

/**
 * 수정주가 이벤트 (#20). 계산은 수집기 calc.price_adjusted 한 곳에서 하고 API는 daily_price_adjusted를 읽는다 (#159).
 * 여기서는 차트 표시용 이벤트 목록(adjustments)만 읽는다.
 */
object PriceAdjustment {
    data class Event(val date: LocalDate, val ratio: BigDecimal, val method: String)
}

@Repository
class PriceAdjustmentRepository(private val jdbc: JdbcClient) {
    /** 종목의 수정 이벤트 전부 (기간 밖 이후 이벤트도 계수에 들어가므로 기간으로 자르지 않는다). 종목당 수십 개 이하. */
    fun findEvents(stockId: Int): List<PriceAdjustment.Event> = jdbc.sql(
        "SELECT event_date, ratio, method FROM price_adjustment_event WHERE stock_id = :id ORDER BY event_date",
    ).param("id", stockId).query { rs, _ ->
        PriceAdjustment.Event(
            date = rs.getObject("event_date", LocalDate::class.java),
            ratio = rs.getBigDecimal("ratio"),
            method = rs.getString("method"),
        )
    }.list()
}
