-- finminer V5: 수정 비율을 기준가로 (#20)
-- V4는 LS rate(소수 둘째 자리 % 반올림)와 LS 수정주가 추정으로 비율을 만들었다. 시험 결과 rate 반올림 오차가
-- 이벤트마다 쌓였다 (000040 이벤트 247개, LS 수정 종가와 상대 0.07% 차이).
-- 거래소 정의대로 비율 = 이벤트일 기준가 / 전일 종가. 기준가는 LS t1305 종가 - 전일대비로 구해 daily_price.base_price에 저장한다.
-- 기준가가 없는 날(t1305가 주지 않는 기간)은 LS rate로 메운다. LS 수정주가 추정(LS_ADJ_INFERRED)은 쓰지 않는다.

DELETE FROM price_adjustment_event WHERE method = 'LS_ADJ_INFERRED';

ALTER TABLE price_adjustment_event DROP CONSTRAINT chk_price_adjustment_event_method;
ALTER TABLE price_adjustment_event ADD CONSTRAINT chk_price_adjustment_event_method
    CHECK (method IN ('BASE_PRICE', 'LS_RATE'));

COMMENT ON TABLE price_adjustment_event IS
    '수정주가 계수 (#20). event_date보다 앞선 가격에 ratio를 곱한다. ratio = 기준가 / 전일 종가 (없으면 LS rate). 현금배당은 반영하지 않음 (총수익 지수는 #18 뒤)';
COMMENT ON COLUMN price_adjustment_event.ratio_error IS '비율 오차(상대값). BASE_PRICE = 0 (원 단위 정수 나눗셈), LS_RATE = rate 반올림(±0.005%p)';
COMMENT ON COLUMN price_adjustment_event.method IS 'BASE_PRICE: 기준가 / 전일 종가 (거래소 정의, 정확). LS_RATE: 기준가가 없는 날 LS t8410 rate로 1 + rate/100';
COMMENT ON COLUMN daily_price.base_price IS '기준가 = LS t1305 종가 - 전일대비 (#20). 평소엔 전일 종가와 같고, 다르면 권리락·분할 등 수정 이벤트';
