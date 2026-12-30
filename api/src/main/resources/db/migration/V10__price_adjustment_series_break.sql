-- finminer V10: 수정주가 계산 시작일 이벤트 SERIES_BREAK (#170)
-- LS 비율(LS_RATE)이 그날 실제 주가와 맞지 않는 이벤트를 검증한다 (014160 대영포장: 1990년대 비율 21~25 가짜 이벤트,
-- 2001-05-28 감자 비율 202인데 실제 ×9.3 → 수정 계수가 NUMERIC(20,10)를 넘어 계산 실패).
-- 가짜 이벤트는 저장하지 않고, 진짜 이벤트인데 비율이 틀린 날은 SERIES_BREAK(ratio = 1)로 남겨
-- calc.price_adjusted가 그날부터 수정주가·총수익을 만든다. 원주가(daily_price)와 LS 원본 값은 그대로.

ALTER TABLE price_adjustment_event DROP CONSTRAINT chk_price_adjustment_event_method;
ALTER TABLE price_adjustment_event ADD CONSTRAINT chk_price_adjustment_event_method
    CHECK (method IN ('BASE_PRICE', 'LS_RATE', 'SERIES_BREAK'));

COMMENT ON COLUMN price_adjustment_event.method IS
    'BASE_PRICE: 기준가 / 전일 종가 (거래소 정의, 정확). LS_RATE: 기준가가 없는 날 LS t8410 rate로 1 + rate/100. '
    'SERIES_BREAK: 수정주가 계산 시작일 (LS 비율이 실제 주가와 맞지 않음, ratio = 1, #170)';
