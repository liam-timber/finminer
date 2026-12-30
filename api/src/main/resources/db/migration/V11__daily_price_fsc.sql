-- finminer V11: 공공데이터포털 금융위원회_주식시세정보 V3 원천 (#185)
-- 날짜·종목마다 시장 구분(KOSPI·KOSDAQ·KONEX)과 시세를 받은 그대로 둔다. 2020-01-02부터 제공.
-- 코넥스·장외에서 코스피·코스닥으로 옮긴 첫날(이전상장일)은 기준가가 공모가라 수정 이벤트로 쓰면 안 된다
-- (232830 2023-06-29: 코넥스 종가 7,570 → 기준가 3,000, 비율 0.396을 이벤트로 써 코넥스 기간 수정주가가 40%로 깎였다).
-- 이 표로 이전상장일을 판단하고, 시점 유니버스에서 코넥스 기간을 뺄 수 있다. LS 일봉 대조 검증에도 쓴다.

CREATE TABLE daily_price_fsc (
    isin           VARCHAR(12)   NOT NULL,
    trade_date     DATE          NOT NULL,
    stock_code     VARCHAR(12)   NOT NULL,
    name           VARCHAR(200)  NOT NULL,
    market         VARCHAR(10)   NOT NULL,
    open_price     INTEGER       NULL,
    high_price     INTEGER       NULL,
    low_price      INTEGER       NULL,
    close_price    INTEGER       NOT NULL,
    change         INTEGER       NULL,
    change_rate    NUMERIC(10,2) NULL,
    volume         BIGINT        NULL,
    trading_value  BIGINT        NULL,
    listed_shares  BIGINT        NULL,
    market_cap     BIGINT        NULL,
    source         VARCHAR(10)   NOT NULL,
    collected_at   TIMESTAMPTZ   NOT NULL DEFAULT now(),
    CONSTRAINT pk_daily_price_fsc PRIMARY KEY (isin, trade_date),
    CONSTRAINT chk_daily_price_fsc_isin CHECK (char_length(isin) = 12),
    CONSTRAINT chk_daily_price_fsc_market CHECK (market IN ('KOSPI', 'KOSDAQ', 'KONEX')),
    CONSTRAINT chk_daily_price_fsc_source CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
);
CREATE INDEX idx_daily_price_fsc_date ON daily_price_fsc (trade_date);

COMMENT ON TABLE daily_price_fsc IS
    '금융위원회_주식시세정보 V3 원천 (#185). 2020-01-02부터. 날짜별 시장 구분·이전상장일 판단·LS 일봉 대조용. 시세 정답은 daily_price. 물리 FK 없음';
COMMENT ON COLUMN daily_price_fsc.isin IS '표준코드 (isinCd). stock.isin과 연결 (코넥스 전용 종목도 저장)';
COMMENT ON COLUMN daily_price_fsc.market IS 'mrktCtg 원본: KOSPI, KOSDAQ, KONEX';
COMMENT ON COLUMN daily_price_fsc.name IS 'itmsNm 원본 (그날 종목명)';
COMMENT ON COLUMN daily_price_fsc.change IS 'vs (전일 대비)';
COMMENT ON COLUMN daily_price_fsc.change_rate IS 'fltRt (등락률 %)';
COMMENT ON COLUMN daily_price_fsc.trading_value IS 'trPrc (거래대금, 원)';
