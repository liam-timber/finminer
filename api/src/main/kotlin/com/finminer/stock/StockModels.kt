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

data class StockPageResponse(
    /** 1부터 */
    val page: Int,
    val size: Int,
    /** 상장 중 전체 종목 수 (페이지와 상관없이 같다) */
    val total: Int,
    /** 최근 거래대금 큰 순, 같으면 종목코드 순. 마지막보다 뒤 페이지면 빈 배열 */
    val items: List<StockSummary>,
)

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

/**
 * Lightweight Charts에 바로 넣는 형식 (`time` = 거래일). 거래가 없던 날은 open·high·low가 null (#22).
 * 원주가는 정수, 수정주가는 소수 둘째 자리 (#20).
 */
data class DailyBar(
    val time: LocalDate,
    val open: BigDecimal?,
    val high: BigDecimal?,
    val low: BigDecimal?,
    val close: BigDecimal,
    /** 수정주가면 수정 거래량 (원 거래량 ÷ 수정 계수) */
    val volume: Long?,
    /** adjusted=true만: 하루 총수익률 (현금배당 포함, 소수). 첫 거래일은 null (#159) */
    val dailyReturn: BigDecimal? = null,
    /** adjusted=true만: 총수익 지수 (첫 거래일 = 1, 현금배당 재투자) (#159) */
    val totalReturnIndex: BigDecimal? = null,
)

/** 수정주가 이벤트 (#20). 이 날보다 앞선 가격에 ratio를 곱했다. */
data class AdjustmentEvent(
    val date: LocalDate,
    /** 예: 50:1 액면분할 = 0.02 */
    val ratio: BigDecimal,
    /** BASE_PRICE: 기준가 / 전일 종가 (정확), LS_RATE: 기준가가 없는 날 LS 수정비율 (소수 둘째 자리 % 반올림),
     *  SERIES_BREAK: 수정주가 시작일 (LS 비율이 실제 주가와 맞지 않아 이 날 앞은 수정주가가 없다, ratio = 1, #170) */
    val method: String,
)

data class DailyBarsResponse(
    val code: String,
    /** false = 원주가 (분할·증자일에 가격이 끊긴다), true = 수정주가.
     *  adjusted=true로 요청해도 그 종목의 수정주가가 아직 계산되지 않았으면 원주가를 주고 false */
    val adjusted: Boolean,
    /** 날짜 오름차순 */
    val bars: List<DailyBar>,
    /** adjusted=true일 때 기간 안의 수정 이벤트 (차트 표시용). 원주가면 빈 목록 */
    val adjustments: List<AdjustmentEvent> = emptyList(),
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
