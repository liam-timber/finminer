package com.finminer.stock

import org.slf4j.LoggerFactory
import org.springframework.boot.context.event.ApplicationReadyEvent
import org.springframework.context.event.EventListener
import org.springframework.jdbc.core.simple.JdbcClient
import org.springframework.scheduling.annotation.Scheduled
import org.springframework.stereotype.Component

/**
 * 종목 검색 목록 (#21). 상장 중 종목(약 2,800개)을 메모리에 올려 이름·초성·코드를 한 번에 비교한다.
 *
 * - DB 인덱스(LIKE, ngram) 대신 메모리: 초성·혼합 입력·띄어쓰기 무시를 SQL로 하기 어렵고, 종목 수가 작다.
 * - 초성은 종목명에서 계산하는 파생 값이라 DB에 저장하지 않는다.
 * - 앱 기동 시 한 번, 그 뒤 30분마다 다시 만든다 (종목 마스터는 하루 한 번 07:30에 바뀐다).
 * - 정렬: 정확히 일치 → 앞부분 일치 → 중간 일치, 같은 순위는 최근 거래대금 순.
 *   (#21은 시가총액 순이지만 시가총액 데이터가 아직 없다. 생기면 바꾼다)
 * - 전 종목 목록(#118)도 같은 목록을 쓴다: 최근 거래대금 큰 순, 같으면 종목코드 순으로 미리 정렬해 둔다.
 */
@Component
class StockSearchIndex(private val jdbc: JdbcClient) {
    private val log = LoggerFactory.getLogger(javaClass)

    data class Entry(
        val summary: StockSummary,
        val normalizedName: String,
        val normalizedCode: String,
        val tradingValueMil: Long?,
    )

    /** 최근 거래대금 큰 순(없으면 맨 뒤), 같으면 종목코드 순. 갱신할 때 통째로 바꿔 페이지끼리 기준이 섞이지 않는다 */
    @Volatile
    private var entries: List<Entry> = emptyList()

    val size: Int get() = entries.size

    @EventListener(ApplicationReadyEvent::class)
    fun onReady() = refresh()

    @Scheduled(initialDelayString = "PT30M", fixedDelayString = "PT30M")
    fun scheduledRefresh() = refresh()

    /** 상장 중 종목과 각 종목의 최근 거래대금을 한 번의 쿼리로 읽는다 (종목마다 따로 조회하지 않음). */
    fun refresh() {
        val loaded = jdbc.sql(
            """
            SELECT s.stock_code, s.name, s.market, s.stock_type, lp.trading_value_mil
            FROM stock s
            LEFT JOIN LATERAL (
                SELECT p.trading_value_mil FROM daily_price p
                WHERE p.stock_id = s.id ORDER BY p.trade_date DESC LIMIT 1
            ) lp ON true
            WHERE s.delisted_date IS NULL
            """.trimIndent(),
        ).query { rs, _ ->
            val summary = StockSummary(
                code = rs.getString("stock_code"),
                name = rs.getString("name"),
                market = Market.valueOf(rs.getString("market")),
                stockType = StockType.valueOf(rs.getString("stock_type")),
            )
            Entry(
                summary = summary,
                normalizedName = Hangul.normalize(summary.name),
                normalizedCode = summary.code.lowercase(),
                tradingValueMil = rs.getLong("trading_value_mil").takeUnless { rs.wasNull() },
            )
        }.list()
        entries = loaded.sortedWith(LIST_ORDER)
        log.info("종목 검색 목록 {}개", loaded.size)
    }

    fun search(query: String, limit: Int): List<StockSummary> {
        val q = Hangul.normalize(query)
        if (q.isEmpty()) return emptyList()
        return entries.asSequence()
            .mapNotNull { e -> rank(e, q)?.let { it to e } }
            .sortedWith(
                compareBy<Pair<Int, Entry>> { it.first }
                    .thenByDescending { it.second.tradingValueMil ?: -1L }
                    .thenBy { it.second.summary.name },
            )
            .take(limit)
            .map { it.second.summary }
            .toList()
    }

    data class Page(val total: Int, val items: List<StockSummary>)

    /** 전 종목 목록 한 페이지 (#118). page는 1부터. 마지막보다 뒤면 빈 목록, total은 그대로 */
    fun page(page: Int, size: Int): Page {
        val snapshot = entries
        val from = (page - 1).toLong() * size
        if (from >= snapshot.size) return Page(snapshot.size, emptyList())
        val to = minOf(from + size, snapshot.size.toLong()).toInt()
        return Page(snapshot.size, snapshot.subList(from.toInt(), to).map { it.summary })
    }

    /** 0: 정확히 일치, 1: 앞부분 일치, 2: 중간 일치, null: 안 맞음. 코드와 이름 중 더 좋은 쪽. */
    private fun rank(e: Entry, q: String): Int? {
        val byCode = when {
            e.normalizedCode == q -> 0
            e.normalizedCode.startsWith(q) -> 1
            else -> null
        }
        val at = Hangul.indexOf(e.normalizedName, q)
        val byName = when {
            at < 0 -> null
            at == 0 && q.length == e.normalizedName.length -> 0
            at == 0 -> 1
            else -> 2
        }
        return listOfNotNull(byCode, byName).minOrNull()
    }

    private companion object {
        val LIST_ORDER: Comparator<Entry> =
            compareByDescending<Entry> { it.tradingValueMil ?: -1L }.thenBy { it.summary.code }
    }
}
