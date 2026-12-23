package com.finminer.config

import org.springframework.beans.factory.annotation.Value
import org.springframework.context.annotation.Configuration
import org.springframework.scheduling.annotation.EnableScheduling
import org.springframework.web.servlet.config.annotation.CorsRegistry
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer

/**
 * 프론트엔드(finminer-web, 다른 출처)가 API를 부를 수 있게 CORS를 연다 (#100).
 * 허용 출처는 WEB_ALLOWED_ORIGINS (쉼표로 여러 개). 조회만 하므로 GET과 사전 요청(OPTIONS)만, 쿠키는 보내지 않는다.
 */
@Configuration
@EnableScheduling
class WebConfig(
    @Value("\${finminer.web.allowed-origins}") private val allowedOrigins: List<String>,
) : WebMvcConfigurer {

    override fun addCorsMappings(registry: CorsRegistry) {
        registry.addMapping("/api/**")
            .allowedOrigins(*allowedOrigins.map { it.trim() }.filter { it.isNotEmpty() }.toTypedArray())
            .allowedMethods("GET", "OPTIONS")
            .allowCredentials(false)
            .maxAge(3600)
    }
}
