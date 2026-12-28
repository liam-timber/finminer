package com.finminer.calendar

import io.swagger.v3.oas.annotations.Operation
import io.swagger.v3.oas.annotations.Parameter
import io.swagger.v3.oas.annotations.tags.Tag
import org.springframework.format.annotation.DateTimeFormat
import org.springframework.http.HttpStatus
import org.springframework.jdbc.core.simple.JdbcClient
import org.springframework.stereotype.Repository
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController
import org.springframework.web.server.ResponseStatusException
import java.time.Clock
import java.time.LocalDate
import java.time.ZoneId
import java.time.temporal.ChronoUnit

// ── 응답 DTO ─────────────────────────────────────────

data class MarketDay(
    val date: LocalDate,
    /** 거래일이면 true */
    val open: Boolean,
    /** 미래 날짜의 예상값 (주말·고정 KRX 휴장·공휴일을 뺀 값, #12·#145·#149). 일봉이 들어오면 실제값으로 바뀐다 */
    val estimated: Boolean,
    /** 휴장 사유 (주말·휴장) 또는 예상 표시. 거래일이면 보통 null */
    val note: String?,
)

data class MarketCalendarResponse(
    val from: LocalDate,
    val to: LocalDate,
    /** 날짜 오름차순. 달력에 없는 날짜(1985-01-04 이전, 내년 말 이후)는 빠진다 */
    val days: List<MarketDay>,
)

@Repository
class MarketCalendarRepository(private val jdbc: JdbcClient) {
    fun find(from: LocalDate, to: LocalDate): List<MarketDay> = jdbc.sql(
        "SELECT trade_date, is_open, note FROM trading_calendar WHERE trade_date BETWEEN :from AND :to ORDER BY trade_date",
    ).param("from", from).param("to", to).query { rs, _ ->
        val note = rs.getString("note")
        MarketDay(
            date = rs.getObject("trade_date", LocalDate::class.java),
            open = rs.getBoolean("is_open"),
            estimated = note?.startsWith(ESTIMATED_NOTE) == true,
            note = note,
        )
    }.list()

    companion object {
        /** 수집기 trading_calendar.NOTE_ESTIMATED와 같은 값 */
        const val ESTIMATED_NOTE = "예상"
    }
}

/** 거래일 달력 (#130). 사용자 웹의 "오늘은 휴장일" 표시·장 운영 달력용. 데이터는 수집기 calc.trading_calendar (#12). */
@Tag(name = "시장")
@RestController
@RequestMapping("/api/market")
class MarketCalendarController(
    private val calendar: MarketCalendarRepository,
    private val clock: Clock = Clock.system(ZoneId.of("Asia/Seoul")),
) {

    @Operation(
        summary = "거래일 달력",
        description = "날짜별 거래일 여부. 기본은 오늘(KST)부터 $DEFAULT_DAYS 일, 최대 $MAX_DAYS 일. " +
            "과거는 실제 거래 기준(일봉이 있는 날), 미래는 예상값 (estimated=true): 주말, 고정 KRX 휴장(신정·근로자의 날·연말 휴장), 공휴일(한국천문연구원 특일 정보, 올해·내년)을 휴장으로. " +
            "note에 사유 (예: 예상·설날). 임시공휴일은 발표 뒤 다음 날 아침 반영.",
    )
    @GetMapping("/calendar")
    fun calendar(
        @Parameter(description = "시작일 (기본: 오늘)", example = "2026-12-22")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) from: LocalDate?,
        @Parameter(description = "끝 날짜 (기본: 시작일 + 30일)", example = "2027-01-21")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) to: LocalDate?,
    ): MarketCalendarResponse {
        val start = from ?: LocalDate.now(clock)
        val end = to ?: start.plusDays(DEFAULT_DAYS)
        if (start.isAfter(end)) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "from($start)이 to($end)보다 늦습니다")
        }
        if (ChronoUnit.DAYS.between(start, end) + 1 > MAX_DAYS) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "기간은 최대 $MAX_DAYS 일입니다")
        }
        return MarketCalendarResponse(from = start, to = end, days = calendar.find(start, end))
    }

    companion object {
        const val DEFAULT_DAYS = 30L
        const val MAX_DAYS = 366L
    }
}
