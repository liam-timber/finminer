package com.finminer.stock

import io.swagger.v3.oas.annotations.Operation
import io.swagger.v3.oas.annotations.Parameter
import io.swagger.v3.oas.annotations.tags.Tag
import jakarta.validation.constraints.Max
import jakarta.validation.constraints.Min
import jakarta.validation.constraints.NotBlank
import jakarta.validation.constraints.Pattern
import jakarta.validation.constraints.Size
import org.springframework.http.HttpStatus
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController
import org.springframework.web.server.ResponseStatusException

/** 종목 검색·상세 (#21). 사용자 웹(finminer-web)이 쓴다. 계약은 OpenAPI 명세(/v3/api-docs). */
@Tag(name = "종목")
@RestController
@RequestMapping("/api/stocks")
class StockController(
    private val searchIndex: StockSearchIndex,
    private val queries: StockQueryRepository,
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

    companion object {
        /** 단축코드: 숫자 6자리, 최근 상장 종목은 영문이 섞임 (예: 0001A0) */
        const val CODE_PATTERN = "^[0-9A-Za-z]{6}$"
    }
}
