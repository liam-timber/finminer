-- finminer V2: 투자자별 일별 순매수 (#27)
-- 기준: docs/erd/erd.dbml (daily_investor_flow)
-- 출처: LS t1717 외인기관종목별동향 (gubun=0 일간순매수, exchgubun=K KRX)

CREATE TABLE daily_investor_flow (
    stock_id       INTEGER     NOT NULL,
    trade_date     DATE        NOT NULL,
    investor_type  VARCHAR(30) NOT NULL,
    net_volume     BIGINT      NOT NULL,
    avg_price      INTEGER     NULL,
    source         VARCHAR(10) NOT NULL,
    collected_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_daily_investor_flow PRIMARY KEY (stock_id, trade_date, investor_type),
    CONSTRAINT chk_daily_investor_flow_investor_type CHECK (investor_type IN (
        'PRIVATE_EQUITY', 'FINANCIAL_INVESTMENT', 'INSURANCE', 'INVESTMENT_TRUST', 'BANK',
        'OTHER_FINANCIAL', 'PENSION_FUND', 'OTHER_CORPORATION', 'INDIVIDUAL',
        'REGISTERED_FOREIGN', 'UNREGISTERED_FOREIGN', 'STATE',
        'INSTITUTION_TOTAL', 'FOREIGN_TOTAL', 'OTHER_TOTAL'
    )),
    CONSTRAINT chk_daily_investor_flow_avg_price CHECK (avg_price IS NULL OR avg_price > 0),
    CONSTRAINT chk_daily_investor_flow_source CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
);
-- 횡단면 조회 (특정일 외국인 순매수 상위 등)
CREATE INDEX idx_daily_investor_flow_date_type ON daily_investor_flow (trade_date, investor_type);

COMMENT ON TABLE daily_investor_flow IS
    '투자자별 일별 순매수 (KRX 기준). 하루 한 종목에 투자자 15행. 합계 항목(기관계·외국인계·기타계)도 원본 그대로. 값이 전부 0인 날(제공 안 됨)은 저장하지 않음. 물리 FK 없음';
COMMENT ON COLUMN daily_investor_flow.investor_type IS
    'LS tjj 코드: 0000 사모펀드, 0001 금융투자(증권), 0002 보험, 0003 투신, 0004 은행, 0005 종금, 0006 기금, 0007 기타법인, 0008 개인, 0009 등록외국인, 0010 미등록외국인, 0011 국가외, 0018 기관계(0000~0006), 0016 외국인계(0009+0010), 0017 기타계(0007+0011)';
COMMENT ON COLUMN daily_investor_flow.net_volume IS '순매수 수량(주). 매도 우위면 음수. LS tjjXXXX_vol';
COMMENT ON COLUMN daily_investor_flow.avg_price IS '단가(원). LS tjjXXXX_dan. 0(거래 없음)은 NULL. 순매수 금액 근사 = net_volume × avg_price';
