-- 수정주가·총수익 지수 (#159). daily_price + price_adjustment_event + dividend로 계산한 파생 테이블.
-- 계산은 수집기 calc.price_adjusted 한 곳. 언제든 종목 단위로 다시 만들 수 있다. 대용량 시계열이라 물리 FK 없이 인덱스만.
CREATE TABLE daily_price_adjusted (
    stock_id            INTEGER         NOT NULL,
    trade_date          DATE            NOT NULL,
    adjust_factor       NUMERIC(20,10)  NOT NULL,
    adj_open            NUMERIC(18,4)   NULL,
    adj_high            NUMERIC(18,4)   NULL,
    adj_low             NUMERIC(18,4)   NULL,
    adj_close           NUMERIC(18,4)   NOT NULL,
    adj_volume          BIGINT          NULL,
    cash_dividend       NUMERIC(18,6)   NULL,
    daily_return        NUMERIC(20,12)  NULL,
    total_return_index  NUMERIC(30,12)  NOT NULL,
    calculated_at       TIMESTAMPTZ     NOT NULL DEFAULT now(),
    CONSTRAINT pk_daily_price_adjusted PRIMARY KEY (stock_id, trade_date),
    CONSTRAINT chk_daily_price_adjusted_factor CHECK (adjust_factor > 0),
    CONSTRAINT chk_daily_price_adjusted_tri CHECK (total_return_index > 0)
);
CREATE INDEX idx_daily_price_adjusted_date ON daily_price_adjusted (trade_date);
COMMENT ON TABLE daily_price_adjusted IS '수정주가·총수익 지수 (파생, #159)';
COMMENT ON COLUMN daily_price_adjusted.adjust_factor IS '이 날보다 뒤 수정 이벤트 ratio의 곱 (최신일 = 1)';
COMMENT ON COLUMN daily_price_adjusted.cash_dividend IS '이 날 배당락된 현금배당 (원/주). 주식배당은 수정 계수에 있어 제외';
COMMENT ON COLUMN daily_price_adjusted.daily_return IS '(종가 + 현금배당) / (전일 종가 x 그날 수정 비율) - 1';
COMMENT ON COLUMN daily_price_adjusted.total_return_index IS '현금배당 재투자 누적 지수 (첫 거래일 = 1)';

-- 증분 판단: 입력 지문이 같으면 최근 구간만, 다르면 그 종목 전체를 다시 계산
CREATE TABLE price_adjusted_state (
    stock_id         INTEGER      NOT NULL,
    input_hash       VARCHAR(64)  NOT NULL,
    last_trade_date  DATE         NOT NULL,
    calculated_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT pk_price_adjusted_state PRIMARY KEY (stock_id),
    CONSTRAINT fk_price_adjusted_state_stock FOREIGN KEY (stock_id) REFERENCES stock (id)
);
COMMENT ON TABLE price_adjusted_state IS 'calc.price_adjusted 증분 판단용 입력 지문 (#159)';
