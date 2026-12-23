-- finminer V4: 수정주가 계수 (#20)
-- 기준: docs/erd/erd.dbml (price_adjustment_event)
-- 수정주가 = 원주가(daily_price) × (그 날보다 뒤에 있는 이벤트 ratio의 곱). 저장하지 않고 API가 읽을 때 계산한다.
-- LS 수정주가(sujung=Y)를 저장하지 않는 이유: 정수 반올림이고, 새 이벤트가 생기면 과거 전체가 다시 매겨져
-- 날마다 받은 값끼리 기준이 달라진다. 대신 원주가 rate와 수정/원 비율에서 이벤트(비율)만 뽑아 쌓는다.

CREATE TABLE price_adjustment_event (
    id           BIGINT         GENERATED ALWAYS AS IDENTITY,
    stock_id     INTEGER        NOT NULL,
    event_date   DATE           NOT NULL,
    ratio        NUMERIC(20,10) NOT NULL,
    ratio_error  NUMERIC(20,10) NOT NULL DEFAULT 0,
    method       VARCHAR(20)    NOT NULL,
    ls_jongchk   BIGINT         NULL,
    ls_rate      NUMERIC(8,2)   NULL,
    source       VARCHAR(10)    NOT NULL,
    created_at   TIMESTAMPTZ    NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ    NOT NULL DEFAULT now(),
    CONSTRAINT pk_price_adjustment_event PRIMARY KEY (id),
    CONSTRAINT uk_price_adjustment_event UNIQUE (stock_id, event_date),
    CONSTRAINT fk_price_adjustment_event_stock FOREIGN KEY (stock_id) REFERENCES stock (id),
    CONSTRAINT chk_price_adjustment_event_ratio CHECK (ratio > 0),
    CONSTRAINT chk_price_adjustment_event_ratio_error CHECK (ratio_error >= 0),
    CONSTRAINT chk_price_adjustment_event_method CHECK (method IN ('LS_RATE', 'LS_ADJ_INFERRED')),
    CONSTRAINT chk_price_adjustment_event_source CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
);
CREATE TRIGGER trg_price_adjustment_event_updated_at BEFORE UPDATE ON price_adjustment_event
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

COMMENT ON TABLE price_adjustment_event IS
    '수정주가 계수 (#20). event_date보다 앞선 가격에 ratio를 곱한다. 현금배당은 반영하지 않음 (총수익 지수는 #18 뒤)';
COMMENT ON COLUMN price_adjustment_event.event_date IS '가격이 끊기는 날 (권리락·분할 변경상장일 등)';
COMMENT ON COLUMN price_adjustment_event.ratio IS 'event_date 이전 가격에 곱할 값. 예: 50:1 분할 = 0.02';
COMMENT ON COLUMN price_adjustment_event.ratio_error IS '추정 오차(상대값). LS_RATE = 0. 더 작은 오차의 추정만 덮어쓴다';
COMMENT ON COLUMN price_adjustment_event.method IS 'LS_RATE: 원주가 행의 rate로 1 + rate/100 (정확). LS_ADJ_INFERRED: LS 수정주가의 수정/원 비율 변화로 추정';
COMMENT ON COLUMN price_adjustment_event.ls_jongchk IS '그날 daily_price.ls_jongchk (근거)';
COMMENT ON COLUMN price_adjustment_event.ls_rate IS '그날 daily_price.ls_rate (근거)';
