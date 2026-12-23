package com.finminer.stock

import java.math.BigDecimal
import java.time.LocalDate

/** DB CHECK 제약(chk_stock_market)과 같은 값. */
enum class Market { KOSPI, KOSDAQ }

/** DB CHECK 제약(chk_stock_stock_type)과 같은 값. */
enum class StockType { COMMON, PREFERRED, REIT, SPAC, OTHER }

// ── 응답 DTO (엔티티를 그대로 내보내지 않는다) ─────────────────

data class StockSummary(
    val code: String,
    val name: String,
    val market: Market,
    val stockType: StockType,
)

data class StockSearchResponse(val items: List<StockSummary>)

data class LatestPrice(
    val date: LocalDate,
    val open: Int?,
    val high: Int?,
    val low: Int?,
    val close: Int,
    val previousClose: Int?,
    val change: Int?,
    /** 등락률 %, 소수 둘째 자리. 전일 종가가 없으면 null */
    val changeRate: BigDecimal?,
    val volume: Long?,
    /** 거래대금 (백만 원) */
    val tradingValueMil: Long?,
)

data class StockDetail(
    val code: String,
    val isin: String,
    val name: String,
    val market: Market,
    val stockType: StockType,
    /** 지금 시장 상장일. 1985년 이전 상장이면 null (#94) */
    val listedDate: LocalDate?,
    /** 상장 중이면 null */
    val delistedDate: LocalDate?,
    /** 최근 거래일 일봉. 없으면 null */
    val latest: LatestPrice?,
)
