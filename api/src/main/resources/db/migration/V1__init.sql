-- finminer V1: 1단계 스키마 (기준 데이터, 일봉, 공시·이벤트·배당, VI, 재무 원본, 수집 이력)
-- 기준: docs/erd/erd.dbml
-- DB: PostgreSQL 17
-- 규칙
--   - ENUM 타입 대신 VARCHAR + CHECK
--   - 고정 길이 코드는 CHAR 대신 VARCHAR + 길이 CHECK (CHAR는 공백 패딩, JPA validate와 타입 불일치)
--   - 대용량 시계열(daily_price, financial_item)은 물리 FK 없음
--   - 시각은 TIMESTAMPTZ (절대 시각으로 저장, 세션 시간대 Asia/Seoul로 표시). 날짜는 DATE
--   - updated_at은 트리거로 갱신 (API·수집기 어느 쪽이 써도 동일)

-- ───────────────────────── 공통 ─────────────────────────

CREATE FUNCTION set_updated_at() RETURNS trigger
    LANGUAGE plpgsql AS
$$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

-- ───────────────────────── 기준 데이터 ─────────────────────────

CREATE TABLE industry (
    id         INTEGER      GENERATED ALWAYS AS IDENTITY,
    code       VARCHAR(20)  NOT NULL,
    name       VARCHAR(100) NOT NULL,
    parent_id  INTEGER      NULL,
    CONSTRAINT pk_industry PRIMARY KEY (id),
    CONSTRAINT uk_industry_code UNIQUE (code),
    CONSTRAINT fk_industry_parent FOREIGN KEY (parent_id) REFERENCES industry (id)
);
COMMENT ON TABLE industry IS 'KRX 업종 분류';
COMMENT ON COLUMN industry.code IS 'KRX 업종 코드';
COMMENT ON COLUMN industry.parent_id IS '상위 업종';

CREATE TABLE company (
    id            INTEGER      GENERATED ALWAYS AS IDENTITY,
    corp_code     VARCHAR(8)   NOT NULL,
    name          VARCHAR(100) NOT NULL,
    name_en       VARCHAR(200) NULL,
    fiscal_month  SMALLINT     NOT NULL DEFAULT 12,
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT pk_company PRIMARY KEY (id),
    CONSTRAINT uk_company_corp_code UNIQUE (corp_code),
    CONSTRAINT chk_company_corp_code    CHECK (char_length(corp_code) = 8),
    CONSTRAINT chk_company_fiscal_month CHECK (fiscal_month BETWEEN 1 AND 12)
);
COMMENT ON TABLE company IS '상장된 적이 있는 회사 (상장폐지 포함)';
COMMENT ON COLUMN company.corp_code IS 'DART 고유번호';
COMMENT ON COLUMN company.name IS '현재 회사명';
COMMENT ON COLUMN company.fiscal_month IS '결산월';
CREATE TRIGGER trg_company_updated_at BEFORE UPDATE ON company
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE stock (
    id                INTEGER      GENERATED ALWAYS AS IDENTITY,
    company_id        INTEGER      NULL,
    stock_code        VARCHAR(6)   NOT NULL,
    isin              VARCHAR(12)  NOT NULL,
    name              VARCHAR(100) NOT NULL,
    market            VARCHAR(10)  NOT NULL,
    industry_id       INTEGER      NULL,
    stock_type        VARCHAR(10)  NOT NULL,
    listed_date       DATE         NULL,
    delisted_date     DATE         NULL,
    delisting_reason  VARCHAR(200) NULL,
    source            VARCHAR(10)  NOT NULL,
    created_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT pk_stock PRIMARY KEY (id),
    CONSTRAINT uk_stock_code_listed UNIQUE (stock_code, listed_date),
    CONSTRAINT fk_stock_company  FOREIGN KEY (company_id)  REFERENCES company (id),
    CONSTRAINT fk_stock_industry FOREIGN KEY (industry_id) REFERENCES industry (id),
    CONSTRAINT chk_stock_stock_code CHECK (char_length(stock_code) = 6),
    CONSTRAINT chk_stock_isin       CHECK (char_length(isin) = 12),
    CONSTRAINT chk_stock_market     CHECK (market IN ('KOSPI', 'KOSDAQ')),
    CONSTRAINT chk_stock_stock_type CHECK (stock_type IN ('COMMON', 'PREFERRED', 'REIT', 'SPAC', 'OTHER')),
    CONSTRAINT chk_stock_source     CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
);
-- 상장 중인 종목끼리 종목코드 유일 (t9945 upsert 키). 폐지 후 재사용된 코드는 delisted_date로 구분
CREATE UNIQUE INDEX uk_stock_code_active ON stock (stock_code) WHERE delisted_date IS NULL;
-- 종목코드 조회는 uk_stock_code_listed (stock_code, listed_date) 인덱스가 맡는다
-- ISIN은 단축코드에서 만들어져 종목코드 재사용 시 같을 수 있어 유일 제약 없이 조회용 인덱스만
CREATE INDEX idx_stock_isin ON stock (isin);
CREATE INDEX idx_stock_company ON stock (company_id);
COMMENT ON TABLE stock IS '종목 마스터 (현재값). 상장폐지 종목도 삭제하지 않음. 1차 출처 LS t9945, ETF 제외';
COMMENT ON COLUMN stock.company_id IS 'DART 고유번호 매핑 후 채움. 매핑 전·회사가 없으면 NULL';
COMMENT ON COLUMN stock.listed_date IS '상장일. t9945에 없어 NULL로 시작, t8410 첫 거래일 또는 상장일 출처로 채움';
COMMENT ON COLUMN stock.stock_type IS '단축코드 끝자리·종목명으로 추정, 안 되면 OTHER';
COMMENT ON COLUMN stock.stock_code IS '단축코드';
COMMENT ON COLUMN stock.isin IS '표준코드';
COMMENT ON COLUMN stock.name IS '현재 종목명';
COMMENT ON COLUMN stock.market IS '현재 시장';
COMMENT ON COLUMN stock.industry_id IS '현재 업종';
COMMENT ON COLUMN stock.delisted_date IS 'NULL = 상장 중';
COMMENT ON CONSTRAINT uk_stock_code_listed ON stock IS '폐지된 종목코드 재사용 대비';
CREATE TRIGGER trg_stock_updated_at BEFORE UPDATE ON stock
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE stock_history (
    id           BIGINT       GENERATED ALWAYS AS IDENTITY,
    stock_id     INTEGER      NOT NULL,
    valid_from   DATE         NOT NULL,
    valid_to     DATE         NULL,
    name         VARCHAR(100) NOT NULL,
    market       VARCHAR(10)  NOT NULL,
    industry_id  INTEGER      NULL,
    CONSTRAINT pk_stock_history PRIMARY KEY (id),
    CONSTRAINT uk_stock_history UNIQUE (stock_id, valid_from),
    CONSTRAINT fk_stock_history_stock    FOREIGN KEY (stock_id)    REFERENCES stock (id),
    CONSTRAINT fk_stock_history_industry FOREIGN KEY (industry_id) REFERENCES industry (id),
    CONSTRAINT chk_stock_history_market CHECK (market IN ('KOSPI', 'KOSDAQ'))
);
COMMENT ON TABLE stock_history IS '종목명·시장·업종 변경 이력 (시점 유니버스용)';
COMMENT ON COLUMN stock_history.valid_to IS 'NULL = 현재';

CREATE TABLE trading_calendar (
    trade_date  DATE         NOT NULL,
    is_open     BOOLEAN      NOT NULL,
    note        VARCHAR(100) NULL,
    CONSTRAINT pk_trading_calendar PRIMARY KEY (trade_date)
);
COMMENT ON TABLE trading_calendar IS '거래일 달력';
COMMENT ON COLUMN trading_calendar.note IS '휴장 사유';

-- ───────────────────────── 시세 (원천) ─────────────────────────

CREATE TABLE daily_price (
    stock_id       INTEGER     NOT NULL,
    trade_date     DATE        NOT NULL,
    open_price     INTEGER     NULL,
    high_price     INTEGER     NULL,
    low_price      INTEGER     NULL,
    close_price    INTEGER     NOT NULL,
    base_price     INTEGER     NULL,
    volume         BIGINT      NULL,
    trading_value      BIGINT       NULL,
    trading_value_mil  BIGINT       NULL,
    market_cap         BIGINT       NULL,
    listed_shares      BIGINT       NULL,
    ls_jongchk         SMALLINT     NULL,
    ls_pricechk        SMALLINT     NULL,
    ls_rate            NUMERIC(8,2) NULL,
    source             VARCHAR(10)  NOT NULL,
    collected_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_daily_price PRIMARY KEY (stock_id, trade_date),
    CONSTRAINT chk_daily_price_source CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
);
CREATE INDEX idx_daily_price_date ON daily_price (trade_date);
COMMENT ON TABLE daily_price IS '원주가 일봉 (수정 전, KRX 기준). 주봉·월봉은 저장하지 않고 계산. 물리 FK 없음';
COMMENT ON COLUMN daily_price.base_price IS '기준가 (수정 계수 검증용)';
COMMENT ON COLUMN daily_price.volume IS '거래량(주)';
COMMENT ON COLUMN daily_price.trading_value IS '거래대금(원). 원 단위가 정확한 출처일 때만';
COMMENT ON COLUMN daily_price.trading_value_mil IS '거래대금(백만 원). LS t8410 value 원본 단위';
COMMENT ON COLUMN daily_price.ls_jongchk IS 'LS t8410 jongchk 원본 (권리락·분할 등 이벤트 표시로 보임, 확인 필요)';
COMMENT ON COLUMN daily_price.ls_pricechk IS 'LS t8410 pricechk 원본 (확인 필요)';
COMMENT ON COLUMN daily_price.ls_rate IS 'LS t8410 rate 원본 (수정 비율로 보임, 확인 필요)';
COMMENT ON COLUMN daily_price.market_cap IS '시가총액(원)';
COMMENT ON COLUMN daily_price.listed_shares IS '상장주식수';

CREATE TABLE vi_event (
    id               BIGINT      GENERATED ALWAYS AS IDENTITY,
    stock_id         INTEGER     NOT NULL,
    vi_type          VARCHAR(10) NOT NULL,
    triggered_at     TIMESTAMPTZ NOT NULL,
    released_at      TIMESTAMPTZ NULL,
    trigger_price    INTEGER     NULL,
    reference_price  INTEGER     NULL,
    source           VARCHAR(10) NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_vi_event PRIMARY KEY (id),
    CONSTRAINT uk_vi_event UNIQUE (stock_id, triggered_at, vi_type),
    CONSTRAINT fk_vi_event_stock FOREIGN KEY (stock_id) REFERENCES stock (id),
    CONSTRAINT chk_vi_event_vi_type CHECK (vi_type IN ('STATIC', 'DYNAMIC')),
    CONSTRAINT chk_vi_event_source  CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
);
CREATE INDEX idx_vi_event_triggered ON vi_event (triggered_at);
COMMENT ON TABLE vi_event IS 'VI 발동 이력 (실시간으로만 수집 가능)';
COMMENT ON COLUMN vi_event.triggered_at IS '발동 시각';
COMMENT ON COLUMN vi_event.released_at IS '해제 시각';
COMMENT ON COLUMN vi_event.trigger_price IS '발동 가격';
COMMENT ON COLUMN vi_event.reference_price IS '발동 기준 가격';

-- ───────────────────────── 공시·이벤트 ─────────────────────────

CREATE TABLE disclosure (
    id              BIGINT       GENERATED ALWAYS AS IDENTITY,
    rcept_no        VARCHAR(14)  NOT NULL,
    company_id      INTEGER      NOT NULL,
    report_name     VARCHAR(300) NOT NULL,
    category        VARCHAR(30)  NULL,
    filer_name      VARCHAR(100) NULL,
    rcept_date      DATE         NOT NULL,
    available_date  DATE         NOT NULL,
    is_correction   BOOLEAN      NOT NULL DEFAULT FALSE,
    remark          VARCHAR(20)  NULL,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT pk_disclosure PRIMARY KEY (id),
    CONSTRAINT uk_disclosure_rcept_no UNIQUE (rcept_no),
    CONSTRAINT fk_disclosure_company FOREIGN KEY (company_id) REFERENCES company (id),
    CONSTRAINT chk_disclosure_rcept_no CHECK (char_length(rcept_no) = 14),
    CONSTRAINT chk_disclosure_category CHECK (category IN ('PERIODIC', 'DIVIDEND', 'CORPORATE_ACTION', 'DESIGNATION', 'OTHER'))
);
CREATE INDEX idx_disclosure_company_date ON disclosure (company_id, rcept_date);
CREATE INDEX idx_disclosure_date ON disclosure (rcept_date);
CREATE INDEX idx_disclosure_category_date ON disclosure (category, rcept_date);
COMMENT ON TABLE disclosure IS 'DART 공시 목록. available_date가 PIT 기준';
COMMENT ON COLUMN disclosure.rcept_no IS 'DART 접수번호';
COMMENT ON COLUMN disclosure.category IS '후속 수집 라우팅';
COMMENT ON COLUMN disclosure.rcept_date IS '접수일';
COMMENT ON COLUMN disclosure.available_date IS '시장 반영 거래일 = 접수일 다음 거래일';
COMMENT ON COLUMN disclosure.is_correction IS '정정공시 여부';
COMMENT ON COLUMN disclosure.remark IS 'DART rm';

CREATE TABLE corporate_event (
    id              BIGINT         GENERATED ALWAYS AS IDENTITY,
    stock_id        INTEGER        NOT NULL,
    event_type      VARCHAR(20)    NOT NULL,
    announced_date  DATE           NULL,
    record_date     DATE           NULL,
    ex_date         DATE           NOT NULL,
    ratio           NUMERIC(20,10) NULL,
    adjust_factor   NUMERIC(20,10) NULL,
    disclosure_id   BIGINT         NULL,
    description     VARCHAR(500)   NULL,
    created_at      TIMESTAMPTZ    NOT NULL DEFAULT now(),
    CONSTRAINT pk_corporate_event PRIMARY KEY (id),
    CONSTRAINT uk_corporate_event UNIQUE (stock_id, event_type, ex_date),
    CONSTRAINT fk_corporate_event_stock      FOREIGN KEY (stock_id)      REFERENCES stock (id),
    CONSTRAINT fk_corporate_event_disclosure FOREIGN KEY (disclosure_id) REFERENCES disclosure (id),
    CONSTRAINT chk_corporate_event_type CHECK (event_type IN (
        'STOCK_SPLIT', 'REVERSE_SPLIT', 'BONUS_ISSUE', 'RIGHTS_OFFERING',
        'CAPITAL_REDUCTION', 'MERGER', 'SPIN_OFF', 'STOCK_DIVIDEND'))
);
-- 수정주가 계산: 종목별 이벤트를 ex_date 순으로 읽음 (유니크 키는 event_type이 두 번째라 이 정렬에 못 씀)
CREATE INDEX idx_corporate_event_stock_ex ON corporate_event (stock_id, ex_date);
COMMENT ON TABLE corporate_event IS '가격 연속성을 깨는 기업 이벤트';
COMMENT ON COLUMN corporate_event.announced_date IS '공시일 (PIT 기준)';
COMMENT ON COLUMN corporate_event.record_date IS '기준일';
COMMENT ON COLUMN corporate_event.ex_date IS '가격이 바뀌는 날';
COMMENT ON COLUMN corporate_event.ratio IS '비율 원본 값';
COMMENT ON COLUMN corporate_event.adjust_factor IS 'ex_date 이전 가격에 곱할 수정 계수';

CREATE TABLE dividend (
    id                  BIGINT        GENERATED ALWAYS AS IDENTITY,
    stock_id            INTEGER       NOT NULL,
    fiscal_year         SMALLINT      NOT NULL,
    dividend_kind       VARCHAR(10)   NOT NULL,
    dividend_type       VARCHAR(10)   NOT NULL,
    announced_date      DATE          NULL,
    record_date         DATE          NOT NULL,
    ex_dividend_date    DATE          NULL,
    payment_date        DATE          NULL,
    dividend_per_share  NUMERIC(15,2) NOT NULL,
    dividend_yield      NUMERIC(8,4)  NULL,
    disclosure_id       BIGINT        NULL,
    source              VARCHAR(10)   NOT NULL,
    created_at          TIMESTAMPTZ   NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ   NOT NULL DEFAULT now(),
    CONSTRAINT pk_dividend PRIMARY KEY (id),
    CONSTRAINT uk_dividend UNIQUE (stock_id, record_date, dividend_kind, dividend_type),
    CONSTRAINT fk_dividend_stock      FOREIGN KEY (stock_id)      REFERENCES stock (id),
    CONSTRAINT fk_dividend_disclosure FOREIGN KEY (disclosure_id) REFERENCES disclosure (id),
    CONSTRAINT chk_dividend_kind   CHECK (dividend_kind IN ('ANNUAL', 'INTERIM', 'QUARTERLY')),
    CONSTRAINT chk_dividend_type   CHECK (dividend_type IN ('CASH', 'STOCK')),
    CONSTRAINT chk_dividend_source CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
);
CREATE INDEX idx_dividend_ex_date ON dividend (ex_dividend_date);
COMMENT ON TABLE dividend IS '배당 (종목 단위)';
COMMENT ON COLUMN dividend.announced_date IS '배당결정 공시일 (PIT 기준)';
COMMENT ON COLUMN dividend.record_date IS '배당 기준일';
COMMENT ON COLUMN dividend.ex_dividend_date IS '배당락일';
COMMENT ON COLUMN dividend.payment_date IS '지급(예정)일';
COMMENT ON COLUMN dividend.dividend_per_share IS '주당 배당금(원) 또는 주식배당 주수';
COMMENT ON COLUMN dividend.dividend_yield IS '시가배당률(%)';
CREATE TRIGGER trg_dividend_updated_at BEFORE UPDATE ON dividend
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ───────────────────────── 재무 (원천) ─────────────────────────

CREATE TABLE financial_report (
    id              BIGINT      GENERATED ALWAYS AS IDENTITY,
    company_id      INTEGER     NOT NULL,
    fiscal_year     SMALLINT    NOT NULL,
    report_code     VARCHAR(10) NOT NULL,
    fs_div          VARCHAR(3)  NOT NULL,
    period_end      DATE        NOT NULL,
    disclosure_id   BIGINT      NOT NULL,
    available_date  DATE        NOT NULL,
    is_latest       BOOLEAN     NOT NULL,
    currency        VARCHAR(3)  NOT NULL DEFAULT 'KRW',
    collected_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT pk_financial_report PRIMARY KEY (id),
    CONSTRAINT uk_financial_report UNIQUE (company_id, fiscal_year, report_code, fs_div, disclosure_id),
    CONSTRAINT fk_financial_report_company    FOREIGN KEY (company_id)    REFERENCES company (id),
    CONSTRAINT fk_financial_report_disclosure FOREIGN KEY (disclosure_id) REFERENCES disclosure (id),
    CONSTRAINT chk_financial_report_code     CHECK (report_code IN ('Q1', 'H1', 'Q3', 'ANNUAL')),
    CONSTRAINT chk_financial_report_fs_div   CHECK (fs_div IN ('CFS', 'OFS')),
    CONSTRAINT chk_financial_report_currency CHECK (char_length(currency) = 3)
);
-- 서비스 조회는 최신 정정본만 보므로 부분 인덱스
CREATE INDEX idx_financial_report_latest ON financial_report (company_id, fs_div) WHERE is_latest;
CREATE INDEX idx_financial_report_available ON financial_report (company_id, fs_div, available_date);
COMMENT ON TABLE financial_report IS '재무 보고서 버전 (정정공시는 새 행)';
COMMENT ON COLUMN financial_report.fiscal_year IS '사업연도';
COMMENT ON COLUMN financial_report.period_end IS '보고 기간 종료일';
COMMENT ON COLUMN financial_report.disclosure_id IS '이 버전의 공시 (원본 또는 정정본)';
COMMENT ON COLUMN financial_report.available_date IS '= disclosure.available_date';
COMMENT ON COLUMN financial_report.is_latest IS '같은 보고서 중 최신 정정본 여부';

CREATE TABLE fs_account (
    id              INTEGER      GENERATED ALWAYS AS IDENTITY,
    statement_type  VARCHAR(3)   NOT NULL,
    account_id      VARCHAR(200) NOT NULL,
    account_name    VARCHAR(200) NOT NULL,
    CONSTRAINT pk_fs_account PRIMARY KEY (id),
    CONSTRAINT uk_fs_account UNIQUE (statement_type, account_id, account_name),
    CONSTRAINT chk_fs_account_statement_type CHECK (statement_type IN ('BS', 'IS', 'CIS', 'CF', 'SCE'))
);
COMMENT ON TABLE fs_account IS 'DART 계정 사전';
COMMENT ON COLUMN fs_account.account_id IS 'DART account_id';

CREATE TABLE financial_item (
    id                   BIGINT        GENERATED ALWAYS AS IDENTITY,
    financial_report_id  BIGINT        NOT NULL,
    fs_account_id        INTEGER       NOT NULL,
    amount               NUMERIC(24,2) NULL,
    cumulative_amount    NUMERIC(24,2) NULL,
    ord                  INTEGER       NULL,
    CONSTRAINT pk_financial_item PRIMARY KEY (id),
    CONSTRAINT uk_financial_item UNIQUE (financial_report_id, fs_account_id)
);
COMMENT ON TABLE financial_item IS 'DART 재무제표 원본 항목. 물리 FK 없음';
COMMENT ON COLUMN financial_item.amount IS '당기 금액 (분기·반기 손익은 3개월 값)';
COMMENT ON COLUMN financial_item.cumulative_amount IS '당기 누적 금액';
COMMENT ON COLUMN financial_item.ord IS 'DART 표시 순서';

-- ───────────────────────── 수집 이력 ─────────────────────────

CREATE TABLE collection_run (
    id             BIGINT      GENERATED ALWAYS AS IDENTITY,
    job_name       VARCHAR(50) NOT NULL,
    target_date    DATE        NULL,
    params         JSONB       NULL,
    status         VARCHAR(10) NOT NULL,
    total_count    INTEGER     NULL,
    success_count  INTEGER     NULL,
    started_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ NULL,
    error_message  TEXT        NULL,
    CONSTRAINT pk_collection_run PRIMARY KEY (id),
    CONSTRAINT chk_collection_run_status CHECK (status IN ('RUNNING', 'SUCCESS', 'FAILED'))
);
CREATE INDEX idx_collection_run_job_date ON collection_run (job_name, target_date);
COMMENT ON TABLE collection_run IS '수집 실행 이력';
COMMENT ON COLUMN collection_run.target_date IS '수집 대상 일자 (백필은 시작일)';
COMMENT ON COLUMN collection_run.params IS '실행 조건';

CREATE TABLE collection_failure (
    id             BIGINT       GENERATED ALWAYS AS IDENTITY,
    run_id         BIGINT       NOT NULL,
    target_key     VARCHAR(100) NOT NULL,
    tr_id          VARCHAR(30)  NULL,
    error_code     VARCHAR(50)  NULL,
    error_message  TEXT         NULL,
    retry_count    INTEGER      NOT NULL DEFAULT 0,
    resolved_at    TIMESTAMPTZ  NULL,
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT pk_collection_failure PRIMARY KEY (id),
    CONSTRAINT fk_collection_failure_run FOREIGN KEY (run_id) REFERENCES collection_run (id)
);
CREATE INDEX idx_collection_failure_run ON collection_failure (run_id);
-- 미해결 건만 재수집하므로 부분 인덱스
CREATE INDEX idx_collection_failure_unresolved ON collection_failure (created_at) WHERE resolved_at IS NULL;
COMMENT ON TABLE collection_failure IS '종목 단위 수집 실패 (미해결만 재수집)';
COMMENT ON COLUMN collection_failure.target_key IS '실패 대상 (종목코드, 접수번호 등)';
COMMENT ON COLUMN collection_failure.tr_id IS '호출한 API·TR 식별자';
COMMENT ON COLUMN collection_failure.resolved_at IS 'NULL = 미해결';
