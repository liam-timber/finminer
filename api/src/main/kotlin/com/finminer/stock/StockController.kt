package com.finminer.stock

import io.swagger.v3.oas.annotations.Operation
import io.swagger.v3.oas.annotations.Parameter
import io.swagger.v3.oas.annotations.tags.Tag
import jakarta.validation.constraints.Max
import jakarta.validation.constraints.Min
import jakarta.validation.constraints.NotBlank
import jakarta.validation.constraints.Pattern
import jakarta.validation.constraints.Size
import org.springframework.format.annotation.DateTimeFormat
import org.springframework.http.HttpStatus
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController
import org.springframework.web.server.ResponseStatusException
import java.time.LocalDate

/** 종목 검색·상세 (#21). 사용자 웹(finminer-web)이 쓴다. 계약은 OpenAPI 명세(/v3/api-docs). */
@Tag(name = "종목")
@RestController
@RequestMapping("/api/stocks")
class StockController(
    private val searchIndex: StockSearchIndex,
    private val queries: StockQueryRepository,
    private val flows: InvestorFlowQueryRepository,
) {

    @Operation(
        summary = "종목 검색",
        description = "이름 부분 일치, 종목코드, 초성(ㅅㅅㅈㅈ, 삼ㅅ). 띄어쓰기·영문 대소문자 무시. " +
            "정확히 일치 → 앞부분 일치 → 중간 일치, 같은 순위는 최근 거래대금 순. 상장 중 종목만.",
    )
    @GetMapping("/search")
    fun search(
        @Parameter(description = "검색어", example = "삼성")
        @RequestParam @NotBlank @Size(max = 50) q: String,
        @Parameter(description = "최대 개수 (1~50)")
        @RequestParam(defaultValue = "20") @Min(1) @Max(50) limit: Int,
    ): StockSearchResponse = StockSearchResponse(searchIndex.search(q, limit))

    @Operation(summary = "종목 상세", description = "기본 정보와 최근 거래일 시세. 없는 코드는 404.")
    @GetMapping("/{code}")
    fun detail(
        @Parameter(description = "종목코드 (6자리)", example = "005930")
        @PathVariable @Pattern(regexp = CODE_PATTERN) code: String,
    ): StockDetail = queries.findDetail(code.uppercase())
        ?: throw ResponseStatusException(HttpStatus.NOT_FOUND, "종목을 찾을 수 없습니다: $code")

    @Operation(
        summary = "일봉",
        description = "원주가 일봉, 날짜 오름차순. Lightweight Charts에 바로 넣는 형식. " +
            "기본은 최근 거래일까지 1년. 최대 $MAX_BARS 개 (1985년부터 전체도 들어감). " +
            "원주가라 분할·증자일에 가격이 끊긴다 (수정주가는 #20 이후 adjusted=true).",
    )
    @GetMapping("/{code}/daily")
    fun daily(
        @Parameter(description = "종목코드 (6자리)", example = "005930")
        @PathVariable @Pattern(regexp = CODE_PATTERN) code: String,
        @Parameter(description = "시작일 (기본: 끝 날짜 1년 전)", example = "2025-12-22")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) from: LocalDate?,
        @Parameter(description = "끝 날짜 (기본: 최근 거래일)", example = "2026-12-22")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) to: LocalDate?,
        @Parameter(description = "수정주가 여부. 지금은 false(원주가)만 지원")
        @RequestParam(defaultValue = "false") adjusted: Boolean,
    ): DailyBarsResponse {
        val stockCode = code.uppercase()
        if (adjusted) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "수정주가는 아직 제공하지 않습니다 (#20). adjusted=false로 요청하세요")
        }
        val result = queries.findDailyBars(stockCode, from, to, MAX_BARS)
            ?: throw ResponseStatusException(HttpStatus.NOT_FOUND, "종목을 찾을 수 없습니다: $code")
        if (result.from.isAfter(result.to)) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "from(${result.from})이 to(${result.to})보다 늦습니다")
        }
        val bars = result.bars
        if (bars.size > MAX_BARS) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "기간이 너무 깁니다. 한 번에 최대 $MAX_BARS 개까지 (기간을 나눠 요청하세요)")
        }
        return DailyBarsResponse(code = stockCode, adjusted = false, bars = bars)
    }

    @Operation(
        summary = "투자자 수급",
        description = "일봉 거래일마다 개인·외국인·기관·기타법인·국가 순매수량(주). 기관은 세부 7개 합 " +
            "(LS 기관계는 2018-11 이전에 국가가 섞여 쓰지 않음). 수급이 없는 날은 0이 아니라 status로 표시: " +
            "NO_TRADE(거래량 0), MISSING(2004년 이전·코넥스 기간·원천 공백). 기본은 최근 거래일까지 1년.",
    )
    @GetMapping("/{code}/investor-flow")
    fun investorFlow(
        @Parameter(description = "종목코드 (6자리)", example = "005930")
        @PathVariable @Pattern(regexp = CODE_PATTERN) code: String,
        @Parameter(description = "시작일 (기본: 끝 날짜 1년 전)", example = "2025-12-22")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) from: LocalDate?,
        @Parameter(description = "끝 날짜 (기본: 최근 거래일)", example = "2026-12-22")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) to: LocalDate?,
    ): InvestorFlowResponse {
        val stockCode = code.uppercase()
        val stockId = queries.findStockId(stockCode)
            ?: throw ResponseStatusException(HttpStatus.NOT_FOUND, "종목을 찾을 수 없습니다: $code")
        val result = flows.find(stockId, from, to, MAX_BARS)
        if (result.from.isAfter(result.to)) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "from(${result.from})이 to(${result.to})보다 늦습니다")
        }
        if (result.days.size > MAX_BARS) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "기간이 너무 깁니다. 한 번에 최대 $MAX_BARS 일까지 (기간을 나눠 요청하세요)")
        }
        return InvestorFlowResponse(code = stockCode, days = result.days)
    }

    companion object {
        /** 단축코드: 숫자 6자리, 최근 상장 종목은 영문이 섞임 (예: 0001A0) */
        const val CODE_PATTERN = "^[0-9A-Za-z]{6}$"

        /** 일봉 최대 개수. LS 일봉은 1985-01-04부터라 한 종목 전체가 약 11,000개 */
        const val MAX_BARS = 15_000
    }
}
