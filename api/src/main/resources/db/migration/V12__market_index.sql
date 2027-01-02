-- finminer V12: 지수와 지수 일봉 (#26). LS t8429(업종차트 일주월) 원본.
-- 코스피(001) 1989-01-26, 코스닥(301) 1996-07-01부터 (실측 2027-01-02). 종목과 비교할 기본 지수는 market이 있는 행.

CREATE TABLE market_index (
    id          INTEGER       GENERATED ALWAYS AS IDENTITY,
    code        VARCHAR(10)   NOT NULL,
    name        VARCHAR(100)  NOT NULL,
    market      VARCHAR(10)   NULL,
    source      VARCHAR(10)   NOT NULL,
    created_at  TIMESTAMPTZ   NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ   NOT NULL DEFAULT now(),
    CONSTRAINT pk_market_index PRIMARY KEY (id),
    CONSTRAINT uk_market_index_code UNIQUE (code),
    CONSTRAINT chk_market_index_market CHECK (market IN ('KOSPI', 'KOSDAQ')),
    CONSTRAINT chk_market_index_source CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
);
-- 시장마다 대표 지수는 하나 (종목과 비교할 기본 지수)
CREATE UNIQUE INDEX uk_market_index_market ON market_index (market) WHERE market IS NOT NULL;
CREATE TRIGGER trg_market_index_updated_at BEFORE UPDATE ON market_index
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
COMMENT ON TABLE market_index IS '수집할 지수 목록 (#26). 수집기가 코드로 upsert';
COMMENT ON COLUMN market_index.code IS 'LS 업종 코드 (t8424 upcode). 001 코스피 종합, 301 코스닥 종합';
COMMENT ON COLUMN market_index.market IS '그 시장의 대표 지수면 시장 (종목과 비교할 기본 지수). 업종 지수는 NULL';

CREATE TABLE index_daily (
    index_id           INTEGER        NOT NULL,
    trade_date         DATE           NOT NULL,
    open_value         NUMERIC(12,2)  NULL,
    high_value         NUMERIC(12,2)  NULL,
    low_value          NUMERIC(12,2)  NULL,
    close_value        NUMERIC(12,2)  NOT NULL,
    volume_k           BIGINT         NULL,
    trading_value_mil  BIGINT         NULL,
    source             VARCHAR(10)    NOT NULL,
    collected_at       TIMESTAMPTZ    NOT NULL DEFAULT now(),
    CONSTRAINT pk_index_daily PRIMARY KEY (index_id, trade_date),
    CONSTRAINT fk_index_daily_index FOREIGN KEY (index_id) REFERENCES market_index (id),
    CONSTRAINT chk_index_daily_source CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
);
CREATE INDEX idx_index_daily_date ON index_daily (trade_date);
COMMENT ON TABLE index_daily IS '지수 일봉 (#26). LS t8429 원본, 장 마감 뒤 매일 최근 14일';
COMMENT ON COLUMN index_daily.volume_k IS 'LS t8429 jdiff_vol 원본 (천 주로 보임, 확인 필요)';
COMMENT ON COLUMN index_daily.trading_value_mil IS 'LS t8429 value 원본 (백만 원으로 보임, 확인 필요)';
