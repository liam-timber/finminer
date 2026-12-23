package com.finminer.stock

import org.springframework.jdbc.core.simple.JdbcClient
import org.springframework.stereotype.Repository
import java.math.BigDecimal
import java.math.MathContext
import java.math.RoundingMode
import java.time.LocalDate

/**
 * 수정주가 (#20). 수정주가 = 원주가 × (그 날보다 뒤에 있는 이벤트 ratio의 곱).
 *
 * - 이벤트는 수집기가 price_adjustment_event에 쌓는다 (기준가 / 전일 종가, 기준가가 없는 날은 LS 수정비율).
 * - 저장하지 않고 읽을 때 곱한다: 새 이벤트가 생기면 과거 전체가 바뀌는 값이라 저장하면 다시 써야 한다.
 * - 계산은 정확한 소수(BigDecimal)로 하고 마지막에 소수 둘째 자리로 반올림한다 (LS 수정주가는 정수 반올림).
 * - 현금배당은 반영하지 않는다 (총수익 지수는 배당 #18 뒤).
 * - 오늘 기준이라 과거 시점에는 몰랐던 이벤트가 들어 있다 (수익률 계산엔 맞고, 가격 수준 조건은 원주가로).
 */
object PriceAdjustment {
    private val MATH = MathContext.DECIMAL64
    private const val PRICE_SCALE = 2

    data class Event(val date: LocalDate, val ratio: BigDecimal, val method: String)

    /** bars(날짜 오름차순, 원주가)에 events(아무 순서, 기간 밖 이후 이벤트 포함)를 적용한다. */
    fun apply(bars: List<DailyBar>, events: List<Event>): List<DailyBar> {
        val ordered = events.sortedBy { it.date }
        val result = ArrayList<DailyBar>(bars.size)
        var factor = BigDecimal.ONE
        var next = ordered.size - 1
        for (bar in bars.asReversed()) {
            while (next >= 0 && ordered[next].date.isAfter(bar.time)) {
                factor = factor.multiply(ordered[next].ratio, MATH)
                next--
            }
            result.add(bar.scaled(factor))
        }
        return result.asReversed()
    }

    private fun DailyBar.scaled(factor: BigDecimal): DailyBar {
        fun price(p: BigDecimal?) = p?.multiply(factor, MATH)?.setScale(PRICE_SCALE, RoundingMode.HALF_UP)
        return DailyBar(
            time = time,
            open = price(open),
            high = price(high),
            low = price(low),
            close = price(close)!!,
            // 분할 50:1 → 거래량 ×50. 계수가 0에 가까운 비정상 값이면 원 거래량
            volume = volume?.let { v ->
                if (factor.signum() > 0) BigDecimal(v).divide(factor, MATH).setScale(0, RoundingMode.HALF_UP).toLong() else v
            },
        )
    }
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
