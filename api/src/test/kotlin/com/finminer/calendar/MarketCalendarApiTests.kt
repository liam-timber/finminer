package com.finminer.calendar

import com.finminer.TestcontainersConfiguration
import org.assertj.core.api.Assertions.assertThat
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc
import org.springframework.context.annotation.Import
import org.springframework.http.HttpStatus
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.test.context.TestPropertySource
import org.springframework.test.web.servlet.assertj.MockMvcTester
import java.time.LocalDate
import java.time.ZoneId

/** 거래일 달력 조회 API (#130). */
@SpringBootTest
@AutoConfigureMockMvc
@Import(TestcontainersConfiguration::class)
@TestPropertySource(properties = ["REDIS_HOST=localhost", "REDIS_PORT=6379", "REDIS_PASSWORD="])
class MarketCalendarApiTests {

    @Autowired lateinit var mvc: MockMvcTester
    @Autowired lateinit var jdbc: JdbcTemplate

    @AfterEach
    fun clean() {
        jdbc.execute("TRUNCATE trading_calendar")
    }

    private fun day(date: LocalDate, open: Boolean, note: String?) =
        jdbc.update("INSERT INTO trading_calendar (trade_date, is_open, note) VALUES (?, ?, ?)", date, open, note)

    @Test
    fun `지정 기간을 날짜 순으로, 예상값은 estimated`() {
        day(LocalDate.of(2026, 12, 24), true, null)
        day(LocalDate.of(2026, 12, 25), false, "휴장")
        day(LocalDate.of(2026, 12, 26), false, "주말")
        day(LocalDate.of(2026, 12, 28), true, "예상")
        day(LocalDate.of(2027, 1, 2), false, "예상·주말")

        val result = mvc.get().uri("/api/market/calendar?from=2026-12-24&to=2027-01-02").exchange()
        assertThat(result).hasStatusOk()
        val json = assertThat(result).bodyJson()
        json.extractingPath("$.days[*].date").isEqualTo(
            listOf("2026-12-24", "2026-12-25", "2026-12-26", "2026-12-28", "2027-01-02"))
        json.extractingPath("$.days[*].open").isEqualTo(listOf(true, false, false, true, false))
        json.extractingPath("$.days[*].estimated").isEqualTo(listOf(false, false, false, true, true))
        json.extractingPath("$.days[1].note").isEqualTo("휴장")
        json.extractingPath("$.from").isEqualTo("2026-12-24")
    }

    @Test
    fun `기본은 오늘부터 30일`() {
        val today = LocalDate.now(ZoneId.of("Asia/Seoul"))
        day(today, true, null)
        day(today.plusDays(30), true, "예상")
        day(today.plusDays(31), true, "예상")   // 기본 기간 밖
        val json = assertThat(mvc.get().uri("/api/market/calendar").exchange()).bodyJson()
        json.extractingPath("$.from").isEqualTo(today.toString())
        json.extractingPath("$.to").isEqualTo(today.plusDays(30).toString())
        json.extractingPath("$.days[*].date").isEqualTo(listOf(today.toString(), today.plusDays(30).toString()))
    }

    @Test
    fun `거꾸로 된 기간과 366일 초과는 400`() {
        assertThat(mvc.get().uri("/api/market/calendar?from=2026-12-31&to=2026-12-01")).hasStatus(HttpStatus.BAD_REQUEST)
        assertThat(mvc.get().uri("/api/market/calendar?from=2026-01-01&to=2027-01-02")).hasStatus(HttpStatus.BAD_REQUEST)  // 367일
        assertThat(mvc.get().uri("/api/market/calendar?from=2026-01-01&to=2027-01-01")).hasStatusOk()  // 366일까지
        assertThat(mvc.get().uri("/api/market/calendar?from=2026-13-01")).hasStatus(HttpStatus.BAD_REQUEST)
    }
}
