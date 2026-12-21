-- finminer V2: 투자자별 일별 순매수 (#27)
-- 기준: docs/erd/erd.dbml (daily_investor_flow)
-- 출처: LS t1717 외인기관종목별동향 (gubun=0 일간순매수, exchgubun=K KRX)
-- 가로형: 종목·날짜 하나에 1행, 투자자 15종이 컬럼 (세로형 대비 행 수 1/15, 2004년부터 전 종목 약 2GB 추정)

CREATE TABLE daily_investor_flow (
    stock_id      INTEGER     NOT NULL,
    trade_date    DATE        NOT NULL,
    private_equity_net          BIGINT      NOT NULL,
    private_equity_price        INTEGER     NULL,
    financial_investment_net    BIGINT      NOT NULL,
    financial_investment_price  INTEGER     NULL,
    insurance_net               BIGINT      NOT NULL,
    insurance_price             INTEGER     NULL,
    investment_trust_net        BIGINT      NOT NULL,
    investment_trust_price      INTEGER     NULL,
    bank_net                    BIGINT      NOT NULL,
    bank_price                  INTEGER     NULL,
    other_financial_net         BIGINT      NOT NULL,
    other_financial_price       INTEGER     NULL,
    pension_fund_net            BIGINT      NOT NULL,
    pension_fund_price          INTEGER     NULL,
    other_corporation_net       BIGINT      NOT NULL,
    other_corporation_price     INTEGER     NULL,
    individual_net              BIGINT      NOT NULL,
    individual_price            INTEGER     NULL,
    registered_foreign_net      BIGINT      NOT NULL,
    registered_foreign_price    INTEGER     NULL,
    unregistered_foreign_net    BIGINT      NOT NULL,
    unregistered_foreign_price  INTEGER     NULL,
    state_net                   BIGINT      NOT NULL,
    state_price                 INTEGER     NULL,
    institution_total_net       BIGINT      NOT NULL,
    institution_total_price     INTEGER     NULL,
    foreign_total_net           BIGINT      NOT NULL,
    foreign_total_price         INTEGER     NULL,
    other_total_net             BIGINT      NOT NULL,
    other_total_price           INTEGER     NULL,
    source        VARCHAR(10) NOT NULL,
    collected_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_daily_investor_flow PRIMARY KEY (stock_id, trade_date),
    CONSTRAINT chk_daily_investor_flow_source CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
);
-- 횡단면 조회 (특정일 외국인 순매수 상위 등)
CREATE INDEX idx_daily_investor_flow_date ON daily_investor_flow (trade_date);

COMMENT ON TABLE daily_investor_flow IS
    '투자자별 일별 순매수 (KRX 기준). 투자자마다 _net(순매수량, 주, 매도 우위면 음수)과 _price(단가, 원, 0이면 NULL). 합계 항목(기관계·외국인계·기타계)도 원본 그대로. 값이 전부 0인 날(제공 안 됨)은 저장하지 않음. 물리 FK 없음';
COMMENT ON COLUMN daily_investor_flow.private_equity_net IS '사모펀드 순매수량(주). LS tjj0000_vol';
COMMENT ON COLUMN daily_investor_flow.financial_investment_net IS '금융투자(증권) 순매수량(주). LS tjj0001_vol';
COMMENT ON COLUMN daily_investor_flow.insurance_net IS '보험 순매수량(주). LS tjj0002_vol';
COMMENT ON COLUMN daily_investor_flow.investment_trust_net IS '투신 순매수량(주). LS tjj0003_vol';
COMMENT ON COLUMN daily_investor_flow.bank_net IS '은행 순매수량(주). LS tjj0004_vol';
COMMENT ON COLUMN daily_investor_flow.other_financial_net IS '종금 순매수량(주). LS tjj0005_vol';
COMMENT ON COLUMN daily_investor_flow.pension_fund_net IS '기금(연기금 등) 순매수량(주). LS tjj0006_vol';
COMMENT ON COLUMN daily_investor_flow.other_corporation_net IS '기타법인 순매수량(주). LS tjj0007_vol';
COMMENT ON COLUMN daily_investor_flow.individual_net IS '개인 순매수량(주). LS tjj0008_vol';
COMMENT ON COLUMN daily_investor_flow.registered_foreign_net IS '등록외국인 순매수량(주). LS tjj0009_vol';
COMMENT ON COLUMN daily_investor_flow.unregistered_foreign_net IS '미등록외국인 순매수량(주). LS tjj0010_vol';
COMMENT ON COLUMN daily_investor_flow.state_net IS '국가외(국가·지자체) 순매수량(주). LS tjj0011_vol';
COMMENT ON COLUMN daily_investor_flow.institution_total_net IS '기관계 = 사모펀드~기금 합 순매수량(주). LS tjj0018_vol';
COMMENT ON COLUMN daily_investor_flow.foreign_total_net IS '외국인계 = 등록 + 미등록 순매수량(주). LS tjj0016_vol';
COMMENT ON COLUMN daily_investor_flow.other_total_net IS '기타계 = 기타법인 + 국가 순매수량(주). LS tjj0017_vol';
COMMENT ON COLUMN daily_investor_flow.private_equity_price IS '사모펀드 단가(원). LS tjj0000_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.financial_investment_price IS '금융투자(증권) 단가(원). LS tjj0001_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.insurance_price IS '보험 단가(원). LS tjj0002_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.investment_trust_price IS '투신 단가(원). LS tjj0003_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.bank_price IS '은행 단가(원). LS tjj0004_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.other_financial_price IS '종금 단가(원). LS tjj0005_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.pension_fund_price IS '기금(연기금 등) 단가(원). LS tjj0006_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.other_corporation_price IS '기타법인 단가(원). LS tjj0007_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.individual_price IS '개인 단가(원). LS tjj0008_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.registered_foreign_price IS '등록외국인 단가(원). LS tjj0009_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.unregistered_foreign_price IS '미등록외국인 단가(원). LS tjj0010_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.state_price IS '국가외(국가·지자체) 단가(원). LS tjj0011_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.institution_total_price IS '기관계 단가(원). LS tjj0018_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.foreign_total_price IS '외국인계 단가(원). LS tjj0016_dan, 0은 NULL';
COMMENT ON COLUMN daily_investor_flow.other_total_price IS '기타계 단가(원). LS tjj0017_dan, 0은 NULL';
