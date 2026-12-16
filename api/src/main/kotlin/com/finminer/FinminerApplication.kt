package com.finminer

import org.springframework.boot.autoconfigure.SpringBootApplication
import org.springframework.boot.runApplication

@SpringBootApplication
class FinminerApplication

fun main(args: Array<String>) {
	runApplication<FinminerApplication>(*args)
}
