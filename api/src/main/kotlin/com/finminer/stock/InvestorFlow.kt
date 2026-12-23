package com.finminer.stock

import org.springframework.jdbc.core.simple.JdbcClient
import org.springframework.stereotype.Repository
import java.sql.ResultSet
import java.time.LocalDate

/**
 * 종목별 투자자 수급 (#104). 원천은 LS t1717 (`daily_investor_flow`, KRX, 2004-01-02~).
 *
 * 데이터 정확성 (#94, #89):
 * - **기관 = 개별 7개 합** (사모·금융투자·보험·투신·은행·기타금융·연기금). LS 기관계(`institution_total_net`)는
 *   2018-11 이전에 국가·지자체가 섞여 있어(국가가 기관계와 기타계에 이중 집계) 쓰지 않는다.
 * - 일봉 거래일마다 상태를 붙인다. 수급이 없는 날을 0으로 채우지 않는다 (0은 "순매수 0"으로 읽힌다).
 */
enum class FlowStatus {
    /** 수급 있음 */
    OK,

    /** 그날 거래량 0 (거래정지 등). 수급이 없는 게 정상 */
    NO_TRADE,

    /** 거래는 있었는데 수급 원천이 없음: 2004년 이전, 코넥스 기간, LS 원천 공백 (#94) */
    MISSING,
}

/** 기관 세부 순매수량(주). 합이 [InvestorFlowDay.institution] */
data class InstitutionDetail(
    val financialInvestment: Long,
    val insurance: Long,
    val investmentTrust: Long,
    val privateEquity: Long,
    val bank: Long,
    val otherFinancial: Long,
    val pensionFund: Long,
)

/** 하루 순매수량(주, 매도 우위면 음수). status가 OK가 아니면 값은 모두 null */
data class InvestorFlowDay(
    val date: LocalDate,
    val status: FlowStatus,
    val individual: Long?,
    /** 외국인 = 등록 + 미등록 */
    val foreign: Long?,
    /** 기관 = 세부 7개 합 (LS 기관계 아님) */
    val institution: Long?,
    val otherCorporation: Long?,
    /** 국가·지자체 */
    val state: Long?,
    val institutionDetail: InstitutionDetail?,
)

data class InvestorFlowResponse(
    val code: String,
    /** 순매수량 단위: 주 */
    val unit: String = "SHARES",
    /** 일봉 거래일 기준, 날짜 오름차순 */
    val days: List<InvestorFlowDay>,
)

@Repository
class InvestorFlowQueryRepository(private val jdbc: JdbcClient) {

    data class Result(val from: LocalDate, val to: LocalDate, val days: List<InvestorFlowDay>)

    /**
     * 일봉 거래일 기준으로 수급을 붙인다 (LEFT JOIN). 쿼리: 최근 거래일 1(to 없을 때) + 본 조회 1.
     * maxDays보다 많으면 maxDays + 1개를 돌려준다 (호출하는 쪽이 판단).
     */
    fun find(stockId: Int, from: LocalDate?, to: LocalDate?, maxDays: Int): Result {
        val end = to ?: jdbc.sql("SELECT max(trade_date) FROM daily_price WHERE stock_id = :id")
            .param("id", stockId).query(LocalDate::class.java).optional().orElse(null)
            ?: LocalDate.now()
        val start = from ?: end.minusYears(1)
        if (start.isAfter(end)) return Result(start, end, emptyList())
        val days = jdbc.sql(
            """
            SELECT p.trade_date, p.volume, f.stock_id IS NOT NULL AS has_flow,
                   f.individual_net, f.foreign_total_net, f.other_corporation_net, f.state_net,
                   f.financial_investment_net, f.insurance_net, f.investment_trust_net, f.private_equity_net,
                   f.bank_net, f.other_financial_net, f.pension_fund_net
            FROM daily_price p
            LEFT JOIN daily_investor_flow f ON f.stock_id = p.stock_id AND f.trade_date = p.trade_date
            WHERE p.stock_id = :id AND p.trade_date BETWEEN :from AND :to
            ORDER BY p.trade_date
            LIMIT :limit
            """.trimIndent(),
        ).param("id", stockId).param("from", start).param("to", end).param("limit", maxDays + 1)
            .query { rs, _ -> day(rs) }.list()
        return Result(start, end, days)
    }

    private fun day(rs: ResultSet): InvestorFlowDay {
        val date = rs.getObject("trade_date", LocalDate::class.java)
        if (!rs.getBoolean("has_flow")) {
            val volume = rs.getObject("volume") as Long?
            val status = if (volume == null || volume == 0L) FlowStatus.NO_TRADE else FlowStatus.MISSING
            return InvestorFlowDay(date, status, null, null, null, null, null, null)
        }
        val detail = InstitutionDetail(
            financialInvestment = rs.getLong("financial_investment_net"),
            insurance = rs.getLong("insurance_net"),
            investmentTrust = rs.getLong("investment_trust_net"),
            privateEquity = rs.getLong("private_equity_net"),
            bank = rs.getLong("bank_net"),
            otherFinancial = rs.getLong("other_financial_net"),
            pensionFund = rs.getLong("pension_fund_net"),
        )
        return InvestorFlowDay(
            date = date,
            status = FlowStatus.OK,
            individual = rs.getLong("individual_net"),
            foreign = rs.getLong("foreign_total_net"),
            institution = with(detail) {
                financialInvestment + insurance + investmentTrust + privateEquity + bank + otherFinancial + pensionFund
            },
            otherCorporation = rs.getLong("other_corporation_net"),
            state = rs.getLong("state_net"),
            institutionDetail = detail,
        )
    }
}
