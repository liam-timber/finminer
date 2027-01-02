package com.finminer.stock

import io.swagger.v3.oas.annotations.Operation
import io.swagger.v3.oas.annotations.Parameter
import io.swagger.v3.oas.annotations.tags.Tag
import org.springframework.format.annotation.DateTimeFormat
import org.springframework.http.HttpStatus
import org.springframework.jdbc.core.simple.JdbcClient
import org.springframework.stereotype.Repository
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController
import org.springframework.web.server.ResponseStatusException
import java.math.BigDecimal
import java.time.LocalDate

/*
 * 지수 목록·일봉 (#201). 원천은 수집기 ls.index_daily (#26, LS t8429). 지수는 수정 계산이 없어 받은 그대로.
 * 시장 대표 지수(market_index.market)만 주소로 연다: KOSPI = 코스피 종합(001), KOSDAQ = 코스닥 종합(301).
 */

data class MarketIndexSummary(
    val market: Market,
    /** LS 업종 코드 (001 코스피, 301 코스닥) */
    val code: String,
    /** 화면 표시 이름 (코스피·코스닥) */
    val name: String,
    /** LS 이름 그대로 (코스피는 "종합") */
    val sourceName: String,
    /** 일봉 첫날·마지막 날. 아직 없으면 null */
    val firstDate: LocalDate?,
    val lastDate: LocalDate?,
)

data class IndexListResponse(val items: List<MarketIndexSummary>)

/** Lightweight Charts에 바로 넣는 형식 (`time` = 거래일). 값은 소수 둘째 자리 */
data class IndexBar(
    val time: LocalDate,
    val open: BigDecimal?,
    val high: BigDecimal?,
    val low: BigDecimal?,
    val close: BigDecimal,
    /** 거래량. LS 원본 단위 그대로 (천 주로 보임, 확인 필요) */
    val volumeK: Long?,
    /** 거래대금. LS 원본 단위 그대로 (백만 원으로 보임, 확인 필요) */
    val tradingValueMil: Long?,
)

data class IndexBarsResponse(
    val market: Market,
    val code: String,
    val name: String,
    /** 날짜 오름차순 */
    val bars: List<IndexBar>,
)

@Repository
class MarketIndexQueryRepository(private val jdbc: JdbcClient) {

    fun findAll(): List<MarketIndexSummary> = jdbc.sql(
        """
        SELECT m.market, m.code, m.name, min(d.trade_date) AS first_date, max(d.trade_date) AS last_date
        FROM market_index m LEFT JOIN index_daily d ON d.index_id = m.id
        WHERE m.market IS NOT NULL
        GROUP BY m.id, m.market, m.code, m.name
        ORDER BY m.market DESC
        """.trimIndent(),
    ).query { rs, _ -> summary(rs.getString("market"), rs.getString("code"), rs.getString("name"),
        rs.getObject("first_date", LocalDate::class.java), rs.getObject("last_date", LocalDate::class.java)) }.list()

    fun findByMarket(market: Market): MarketIndexSummary? = findAll().firstOrNull { it.market == market }

    /** from~to 일봉. limit보다 많으면 limit + 1개 (호출 쪽에서 기간이 너무 긴지 판단) */
    fun findBars(code: String, from: LocalDate, to: LocalDate, limit: Int): List<IndexBar> = jdbc.sql(
        """
        SELECT d.trade_date, d.open_value, d.high_value, d.low_value, d.close_value, d.volume_k, d.trading_value_mil
        FROM index_daily d JOIN market_index m ON m.id = d.index_id
        WHERE m.code = :code AND d.trade_date BETWEEN :from AND :to
        ORDER BY d.trade_date
        LIMIT :limit
        """.trimIndent(),
    ).param("code", code).param("from", from).param("to", to).param("limit", limit + 1).query { rs, _ ->
        IndexBar(
            time = rs.getObject("trade_date", LocalDate::class.java),
            open = rs.getBigDecimal("open_value"),
            high = rs.getBigDecimal("high_value"),
            low = rs.getBigDecimal("low_value"),
            close = rs.getBigDecimal("close_value"),
            volumeK = rs.getObject("volume_k") as Long?,
            tradingValueMil = rs.getObject("trading_value_mil") as Long?,
        )
    }.list()

    private fun summary(market: String, code: String, sourceName: String, first: LocalDate?, last: LocalDate?) =
        Market.valueOf(market).let { m ->
            MarketIndexSummary(m, code, DISPLAY_NAMES.getValue(m), sourceName, first, last)
        }

    companion object {
        val DISPLAY_NAMES = mapOf(Market.KOSPI to "코스피", Market.KOSDAQ to "코스닥")
    }
}

@Tag(name = "지수")
@RestController
@RequestMapping("/api/indexes")
class MarketIndexController(private val indexes: MarketIndexQueryRepository) {

    @Operation(
        summary = "지수 목록",
        description = "시장 대표 지수 (코스피 종합, 코스닥 종합)와 일봉이 있는 기간. 코스피 1989-01-26, 코스닥 1996-07-01부터.",
    )
    @GetMapping
    fun list(): IndexListResponse = IndexListResponse(indexes.findAll())

    @Operation(
        summary = "지수 일봉",
        description = "시장 대표 지수 일봉, 날짜 오름차순. Lightweight Charts에 바로 넣는 형식 (종목 일봉과 같은 모양). " +
            "기본은 최근 거래일까지 1년. 최대 ${StockController.MAX_BARS} 개 (전체 기간도 들어감). " +
            "장 마감 뒤 매일 18:30 수집 (LS 업종차트). 지수는 수정 계산 없이 받은 그대로. " +
            "거래량(volumeK)·거래대금(tradingValueMil)은 LS 원본 단위 (천 주·백만 원으로 보임, 확인 필요).",
    )
    @GetMapping("/{market}/daily")
    fun daily(
        @Parameter(description = "시장 (KOSPI, KOSDAQ)", example = "KOSPI")
        @PathVariable market: Market,
        @Parameter(description = "시작일 (기본: 끝 날짜 1년 전)", example = "2025-12-30")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) from: LocalDate?,
        @Parameter(description = "끝 날짜 (기본: 최근 거래일)", example = "2026-12-30")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) to: LocalDate?,
    ): IndexBarsResponse {
        val index = indexes.findByMarket(market)
            ?: throw ResponseStatusException(HttpStatus.NOT_FOUND, "$market 지수가 아직 없습니다")
        val end = to ?: index.lastDate ?: LocalDate.now()
        val start = from ?: end.minusYears(1)
        if (start.isAfter(end)) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "from($start)이 to($end)보다 늦습니다")
        }
        val bars = indexes.findBars(index.code, start, end, StockController.MAX_BARS)
        if (bars.size > StockController.MAX_BARS) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST,
                "기간이 너무 깁니다. 한 번에 최대 ${StockController.MAX_BARS} 개까지 (기간을 나눠 요청하세요)")
        }
        return IndexBarsResponse(market = market, code = index.code, name = index.name, bars = bars)
    }
}
