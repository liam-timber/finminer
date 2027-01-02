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

/** 종목 목록(#118)·검색·상세 (#21)·배당 (#147). 사용자 웹(finminer-web)이 쓴다. 연동 기준은 OpenAPI 명세(/v3/api-docs). */
@Tag(name = "종목")
@RestController
@RequestMapping("/api/stocks")
class StockController(
    private val searchIndex: StockSearchIndex,
    private val queries: StockQueryRepository,
    private val flows: InvestorFlowQueryRepository,
    private val adjustments: PriceAdjustmentRepository,
    private val dividends: DividendQueryRepository,
) {

    @Operation(
        summary = "전 종목 목록",
        description = "상장 중인 종목 전체를 페이지로 (검색과 같은 목록, 30분마다 갱신). " +
            "최근 거래대금 큰 순, 같으면 종목코드 순. 마지막보다 뒤 페이지는 items가 빈 배열이고 total은 그대로.",
    )
    @GetMapping
    fun list(
        @Parameter(description = "페이지 (1부터)")
        @RequestParam(defaultValue = "1") @Min(1) page: Int,
        @Parameter(description = "페이지 크기 (1~100)")
        @RequestParam(defaultValue = "20") @Min(1) @Max(100) size: Int,
    ): StockPageResponse {
        val result = searchIndex.page(page, size)
        return StockPageResponse(page = page, size = size, total = result.total, items = result.items)
    }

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
        description = "일봉, 날짜 오름차순. Lightweight Charts에 바로 넣는 형식. " +
            "기본은 최근 거래일까지 1년. 최대 $MAX_BARS 개 (1985년부터 전체도 들어감). " +
            "adjusted=false(기본): 원주가, 분할·증자일에 가격이 끊긴다. " +
            "adjusted=true: 수정주가 (분할·병합·증자 반영, 소수 둘째 자리, 거래량도 수정)와 총수익 " +
            "(dailyReturn: 현금배당 포함 하루 수익률, totalReturnIndex: 첫 거래일 = 1, 배당 재투자). " +
            "수집기가 매일 저녁 계산해 두는 값이라 그날 일봉이 들어온 직후(20:40 전)에는 마지막 날이 빠질 수 있다. " +
            "그 종목이 아직 계산되지 않았으면 원주가를 주고 adjusted=false. " +
            "adjustments에 SERIES_BREAK가 있는 종목은 그 날부터만 수정주가가 있다 (옛 LS 비율이 실제 주가와 맞지 않음). " +
            "2001년 이전은 금액 없는 현금배당이 빠져 총수익이 실제보다 낮다. " +
            "수정주가는 오늘 기준이라 과거 시점에 몰랐던 이벤트가 반영돼 있다 (가격 수준 조건엔 원주가).",
    )
    @GetMapping("/{code}/daily")
    fun daily(
        @Parameter(description = "종목코드 (6자리)", example = "005930")
        @PathVariable @Pattern(regexp = CODE_PATTERN) code: String,
        @Parameter(description = "시작일 (기본: 끝 날짜 1년 전)", example = "2025-12-22")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) from: LocalDate?,
        @Parameter(description = "끝 날짜 (기본: 최근 거래일)", example = "2026-12-22")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) to: LocalDate?,
        @Parameter(description = "true면 수정주가 (#20)")
        @RequestParam(defaultValue = "false") adjusted: Boolean,
    ): DailyBarsResponse {
        val stockCode = code.uppercase()
        val result = queries.findDailyBars(stockCode, from, to, MAX_BARS)
            ?: throw ResponseStatusException(HttpStatus.NOT_FOUND, "종목을 찾을 수 없습니다: $code")
        if (result.from.isAfter(result.to)) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "from(${result.from})이 to(${result.to})보다 늦습니다")
        }
        if (result.bars.size > MAX_BARS) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "기간이 너무 깁니다. 한 번에 최대 $MAX_BARS 개까지 (기간을 나눠 요청하세요)")
        }
        if (!adjusted) return DailyBarsResponse(code = stockCode, adjusted = false, bars = result.bars)

        val adjustedBars = queries.findAdjustedBars(result.stockId, result.from, result.to, MAX_BARS)
        if (adjustedBars.isEmpty() && result.bars.isNotEmpty()) {
            // 아직 계산되지 않은 종목 (예: #170 014160): 원주가를 adjusted=false로
            return DailyBarsResponse(code = stockCode, adjusted = false, bars = result.bars)
        }
        val events = adjustments.findEvents(result.stockId)
        return DailyBarsResponse(
            code = stockCode,
            adjusted = true,
            bars = adjustedBars,
            adjustments = events
                .filter { !it.date.isBefore(result.from) && !it.date.isAfter(result.to) }
                .map { AdjustmentEvent(it.date, plain(it.ratio), it.method) },
        )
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

    @Operation(
        summary = "배당 이력",
        description = "종목의 배당, 기준일 오름차순 (같은 날은 현금 → 주식). 기본은 전체 기간 (1980년대부터, 종목당 수백 건 이하). " +
            "yearly는 결산 연도별 합계 (현금 원/주, 주식배당 주당 교부 주식 수 따로). " +
            "perShare는 그 당시 1주 기준 원본이고, adjustedPerShare·adjustedCashPerShare는 지금 주식 기준 (액면분할 반영, " +
            "예: 삼성전자 2004 결산 5,000원 → 100원). 수정 계수가 아직 없으면 null, 주식배당은 null. " +
            "주의: 현금배당은 출처에 금액이 있는 것만 있어, 금액 없이 배당률만 있던 옛 배당(대부분 2001년 이전)은 빠져 있다. " +
            "결산·중간·분기 구분과 결산 연도는 결산월·기준일로 추정한 값. 일반배당만 (차등배당 제외). " +
            "출처: 공공데이터포털 금융위원회_주식배당정보 (공공누리 제2유형).",
    )
    @GetMapping("/{code}/dividends")
    fun dividends(
        @Parameter(description = "종목코드 (6자리)", example = "005930")
        @PathVariable @Pattern(regexp = CODE_PATTERN) code: String,
        @Parameter(description = "기준일 시작 (기본: 처음부터)", example = "2020-01-01")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) from: LocalDate?,
        @Parameter(description = "기준일 끝 (기본: 끝까지)", example = "2026-12-31")
        @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) to: LocalDate?,
    ): DividendHistoryResponse {
        val stockCode = code.uppercase()
        val stockId = queries.findStockId(stockCode)
            ?: throw ResponseStatusException(HttpStatus.NOT_FOUND, "종목을 찾을 수 없습니다: $code")
        if (from != null && to != null && from.isAfter(to)) {
            throw ResponseStatusException(HttpStatus.BAD_REQUEST, "from($from)이 to($to)보다 늦습니다")
        }
        val items = dividends.findByStock(stockId, from, to)
        return DividendHistoryResponse(code = stockCode, items = items, yearly = DividendQueryRepository.yearly(items))
    }

    /** 0.0200000000 → 0.02, 50.0000000000 → 50 (5E+1처럼 지수 표기가 되지 않게) */
    private fun plain(x: java.math.BigDecimal) = x.stripTrailingZeros().let { if (it.scale() < 0) it.setScale(0) else it }

    companion object {
        /** 단축코드: 숫자 6자리, 최근 상장 종목은 영문이 섞임 (예: 0001A0) */
        const val CODE_PATTERN = "^[0-9A-Za-z]{6}$"

        /** 일봉 최대 개수. LS 일봉은 1985-01-04부터라 한 종목 전체가 약 11,000개 */
        const val MAX_BARS = 15_000
    }
}
