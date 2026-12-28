-- 공휴일 원천 (#149): 공공데이터포털 한국천문연구원_특일 정보 getRestDeInfo, 받은 그대로.
-- 거래일 달력(trading_calendar)의 미래 예상값에 쓴다. 과거 휴장은 일봉 기준이라 이 표를 쓰지 않는다.
CREATE TABLE public_holiday (
    holiday_date  DATE         NOT NULL,
    name          VARCHAR(50)  NOT NULL,
    date_kind     VARCHAR(2)   NULL,
    is_holiday    BOOLEAN      NOT NULL,
    source        VARCHAR(10)  NOT NULL,
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT pk_public_holiday PRIMARY KEY (holiday_date, name),
    CONSTRAINT chk_public_holiday_source CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
);
CREATE TRIGGER trg_public_holiday_updated_at BEFORE UPDATE ON public_holiday
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
COMMENT ON TABLE public_holiday IS '공휴일 (한국천문연구원 특일 정보, #149)';
COMMENT ON COLUMN public_holiday.name IS '출처 이름 그대로';
COMMENT ON COLUMN public_holiday.date_kind IS '출처 dateKind 원본';
COMMENT ON COLUMN public_holiday.is_holiday IS '출처 isHoliday = Y';
