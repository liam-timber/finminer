package com.finminer.stock

import org.junit.jupiter.api.Test
import kotlin.test.assertEquals

class HangulTest {

    @Test
    fun `초성 추출`() {
        assertEquals('ㅅ', Hangul.chosungOf('삼'))
        assertEquals('ㄲ', Hangul.chosungOf('꿈'))
        assertEquals(null, Hangul.chosungOf('A'))
    }

    @Test
    fun `글자·초성 혼합 위치 찾기`() {
        val name = Hangul.normalize("삼성전자")
        assertEquals(0, Hangul.indexOf(name, "ㅅㅅ"))
        assertEquals(0, Hangul.indexOf(name, "삼ㅅ"))
        assertEquals(2, Hangul.indexOf(name, "ㅈㅈ"))
        assertEquals(-1, Hangul.indexOf(name, "ㄱ"))
    }

    @Test
    fun `쌍자음은 그 자체로만 맞는다`() {
        val name = Hangul.normalize("꿈비")
        assertEquals(0, Hangul.indexOf(name, "ㄲ"))
        assertEquals(-1, Hangul.indexOf(name, "ㄱ"))
    }

    @Test
    fun `정규화는 공백 제거, 소문자, NFC`() {
        val nfd = java.text.Normalizer.normalize("SK 하이닉스", java.text.Normalizer.Form.NFD)
        assertEquals("sk하이닉스", Hangul.normalize(nfd))
    }
}
