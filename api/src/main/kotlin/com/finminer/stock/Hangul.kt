package com.finminer.stock

import java.text.Normalizer
import java.util.Locale

/**
 * 종목 검색용 한글 처리 (#21).
 *
 * - 초성: `ㅅㅅㅈㅈ` → 삼성전자. 글자와 초성을 섞어 써도 된다 (`삼ㅅ`).
 * - 쌍자음은 그 자체로만 맞는다 (`ㄲ`은 `ㄲ`, `ㄱ`은 `ㄱ`).
 * - 비교 전에 NFC 정규화, 공백 제거, 영문 소문자. macOS 입력은 한글을 자모로 나눈(NFD) 상태로 보낼 수 있다.
 */
object Hangul {
    private const val SYLLABLE_START = 0xAC00
    private const val SYLLABLE_END = 0xD7A3
    private const val SYLLABLES_PER_CHOSUNG = 21 * 28

    private val CHOSUNG = charArrayOf(
        'ㄱ', 'ㄲ', 'ㄴ', 'ㄷ', 'ㄸ', 'ㄹ', 'ㅁ', 'ㅂ', 'ㅃ', 'ㅅ',
        'ㅆ', 'ㅇ', 'ㅈ', 'ㅉ', 'ㅊ', 'ㅋ', 'ㅌ', 'ㅍ', 'ㅎ',
    )
    private val CHOSUNG_SET = CHOSUNG.toSet()

    fun normalize(text: String): String =
        Normalizer.normalize(text, Normalizer.Form.NFC)
            .filterNot { it.isWhitespace() }
            .lowercase(Locale.ROOT)

    /** 한글 음절이면 초성, 아니면 null. */
    fun chosungOf(c: Char): Char? =
        if (c.code in SYLLABLE_START..SYLLABLE_END) CHOSUNG[(c.code - SYLLABLE_START) / SYLLABLES_PER_CHOSUNG] else null

    fun isChosung(c: Char): Boolean = c in CHOSUNG_SET

    /** 검색어 한 글자가 이름 한 글자와 맞는지. 검색어 글자가 초성이면 이름 글자의 초성과 비교한다. */
    private fun charMatches(nameChar: Char, queryChar: Char): Boolean =
        nameChar == queryChar || (isChosung(queryChar) && chosungOf(nameChar) == queryChar)

    /** 정규화된 name 안에서 정규화된 query가 처음 맞는 위치. 없으면 -1. */
    fun indexOf(name: String, query: String): Int {
        if (query.isEmpty() || query.length > name.length) return -1
        for (start in 0..name.length - query.length) {
            var ok = true
            for (j in query.indices) {
                if (!charMatches(name[start + j], query[j])) {
                    ok = false
                    break
                }
            }
            if (ok) return start
        }
        return -1
    }
}
