-- finminer V1: 1단계 스키마 (기준 데이터, 일봉, 공시·이벤트·배당, VI, 재무 원본, 수집 이력)
-- 기준: docs/erd/erd.dbml
-- 규칙: ENUM 대신 VARCHAR + CHECK, 대용량 시계열(daily_price, financial_item)은 물리 FK 없음
-- 시각(DATETIME)은 KST(Asia/Seoul) 기준

-- ───────────────────────── 기준 데이터 ─────────────────────────

CREATE TABLE industry (
    id         INT          NOT NULL AUTO_INCREMENT,
    code       VARCHAR(20)  NOT NULL COMMENT 'KRX 업종 코드',
    name       VARCHAR(100) NOT NULL,
    parent_id  INT          NULL COMMENT '상위 업종',
    PRIMARY KEY (id),
    UNIQUE KEY uk_industry_code (code),
    CONSTRAINT fk_industry_parent FOREIGN KEY (parent_id) REFERENCES industry (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='KRX 업종 분류';

CREATE TABLE company (
    id            INT          NOT NULL AUTO_INCREMENT,
    corp_code     CHAR(8)      NOT NULL COMMENT 'DART 고유번호',
    name          VARCHAR(100) NOT NULL COMMENT '현재 회사명',
    name_en       VARCHAR(200) NULL,
    fiscal_month  TINYINT      NOT NULL DEFAULT 12 COMMENT '결산월',
    created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_company_corp_code (corp_code),
    CONSTRAINT chk_company_fiscal_month CHECK (fiscal_month BETWEEN 1 AND 12)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='상장된 적이 있는 회사 (상장폐지 포함)';

CREATE TABLE stock (
    id                INT          NOT NULL AUTO_INCREMENT,
    company_id        INT          NOT NULL,
    stock_code        CHAR(6)      NOT NULL COMMENT '단축코드',
    isin              CHAR(12)     NOT NULL COMMENT '표준코드',
    name              VARCHAR(100) NOT NULL COMMENT '현재 종목명',
    market            VARCHAR(10)  NOT NULL COMMENT '현재 시장',
    industry_id       INT          NULL COMMENT '현재 업종',
    stock_type        VARCHAR(10)  NOT NULL,
    listed_date       DATE         NOT NULL,
    delisted_date     DATE         NULL COMMENT 'NULL = 상장 중',
    delisting_reason  VARCHAR(200) NULL,
    created_at        DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at        DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_stock_isin (isin),
    UNIQUE KEY uk_stock_code_listed (stock_code, listed_date) COMMENT '폐지된 종목코드 재사용 대비',
    KEY idx_stock_code (stock_code),
    KEY idx_stock_company (company_id),
    FULLTEXT KEY ft_stock_name (name) WITH PARSER ngram,
    CONSTRAINT fk_stock_company  FOREIGN KEY (company_id)  REFERENCES company (id),
    CONSTRAINT fk_stock_industry FOREIGN KEY (industry_id) REFERENCES industry (id),
    CONSTRAINT chk_stock_market     CHECK (market IN ('KOSPI', 'KOSDAQ')),
    CONSTRAINT chk_stock_stock_type CHECK (stock_type IN ('COMMON', 'PREFERRED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='종목 마스터 (현재값). 상장폐지 종목도 삭제하지 않음';

CREATE TABLE stock_history (
    id           BIGINT       NOT NULL AUTO_INCREMENT,
    stock_id     INT          NOT NULL,
    valid_from   DATE         NOT NULL,
    valid_to     DATE         NULL COMMENT 'NULL = 현재',
    name         VARCHAR(100) NOT NULL,
    market       VARCHAR(10)  NOT NULL,
    industry_id  INT          NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uk_stock_history (stock_id, valid_from),
    CONSTRAINT fk_stock_history_stock    FOREIGN KEY (stock_id)    REFERENCES stock (id),
    CONSTRAINT fk_stock_history_industry FOREIGN KEY (industry_id) REFERENCES industry (id),
    CONSTRAINT chk_stock_history_market CHECK (market IN ('KOSPI', 'KOSDAQ'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='종목명·시장·업종 변경 이력 (시점 유니버스용)';

CREATE TABLE trading_calendar (
    trade_date  DATE         NOT NULL,
    is_open     BOOLEAN      NOT NULL,
    note        VARCHAR(100) NULL COMMENT '휴장 사유',
    PRIMARY KEY (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='거래일 달력';

-- ───────────────────────── 시세 (원천) ─────────────────────────

CREATE TABLE daily_price (
    stock_id       INT         NOT NULL,
    trade_date     DATE        NOT NULL,
    open_price     INT         NULL,
    high_price     INT         NULL,
    low_price      INT         NULL,
    close_price    INT         NOT NULL,
    base_price     INT         NULL COMMENT '기준가 (수정 계수 검증용)',
    volume         BIGINT      NULL COMMENT '거래량(주)',
    trading_value  BIGINT      NULL COMMENT '거래대금(원)',
    market_cap     BIGINT      NULL COMMENT '시가총액(원)',
    listed_shares  BIGINT      NULL COMMENT '상장주식수',
    source         VARCHAR(10) NOT NULL,
    collected_at   DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (stock_id, trade_date),
    KEY idx_daily_price_date (trade_date),
    CONSTRAINT chk_daily_price_source CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='원주가 일봉 (수정 전). 물리 FK 없음';

CREATE TABLE vi_event (
    id               BIGINT      NOT NULL AUTO_INCREMENT,
    stock_id         INT         NOT NULL,
    vi_type          VARCHAR(10) NOT NULL,
    triggered_at     DATETIME    NOT NULL COMMENT '발동 시각',
    released_at      DATETIME    NULL COMMENT '해제 시각',
    trigger_price    INT         NULL COMMENT '발동 가격',
    reference_price  INT         NULL COMMENT '발동 기준 가격',
    source           VARCHAR(10) NOT NULL,
    created_at       DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_vi_event (stock_id, triggered_at, vi_type),
    KEY idx_vi_event_triggered (triggered_at),
    CONSTRAINT fk_vi_event_stock FOREIGN KEY (stock_id) REFERENCES stock (id),
    CONSTRAINT chk_vi_event_vi_type CHECK (vi_type IN ('STATIC', 'DYNAMIC')),
    CONSTRAINT chk_vi_event_source  CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='VI 발동 이력 (실시간으로만 수집 가능)';

-- ───────────────────────── 공시·이벤트 ─────────────────────────

CREATE TABLE disclosure (
    id              BIGINT       NOT NULL AUTO_INCREMENT,
    rcept_no        CHAR(14)     NOT NULL COMMENT 'DART 접수번호',
    company_id      INT          NOT NULL,
    report_name     VARCHAR(300) NOT NULL,
    category        VARCHAR(30)  NULL COMMENT '후속 수집 라우팅',
    filer_name      VARCHAR(100) NULL,
    rcept_date      DATE         NOT NULL COMMENT '접수일',
    available_date  DATE         NOT NULL COMMENT '시장 반영 거래일 = 접수일 다음 거래일',
    is_correction   BOOLEAN      NOT NULL DEFAULT FALSE COMMENT '정정공시 여부',
    remark          VARCHAR(20)  NULL COMMENT 'DART rm',
    created_at      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_disclosure_rcept_no (rcept_no),
    KEY idx_disclosure_company_date (company_id, rcept_date),
    KEY idx_disclosure_date (rcept_date),
    KEY idx_disclosure_category_date (category, rcept_date),
    CONSTRAINT fk_disclosure_company FOREIGN KEY (company_id) REFERENCES company (id),
    CONSTRAINT chk_disclosure_category CHECK (category IN ('PERIODIC', 'DIVIDEND', 'CORPORATE_ACTION', 'DESIGNATION', 'OTHER'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='DART 공시 목록. available_date가 PIT 기준';

CREATE TABLE corporate_event (
    id              BIGINT         NOT NULL AUTO_INCREMENT,
    stock_id        INT            NOT NULL,
    event_type      VARCHAR(20)    NOT NULL,
    announced_date  DATE           NULL COMMENT '공시일 (PIT 기준)',
    record_date     DATE           NULL COMMENT '기준일',
    ex_date         DATE           NOT NULL COMMENT '가격이 바뀌는 날',
    ratio           DECIMAL(20,10) NULL COMMENT '비율 원본 값',
    adjust_factor   DECIMAL(20,10) NULL COMMENT 'ex_date 이전 가격에 곱할 수정 계수',
    disclosure_id   BIGINT         NULL,
    description     VARCHAR(500)   NULL,
    created_at      DATETIME       NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_corporate_event (stock_id, event_type, ex_date),
    KEY idx_corporate_event_stock_ex (stock_id, ex_date),
    CONSTRAINT fk_corporate_event_stock      FOREIGN KEY (stock_id)      REFERENCES stock (id),
    CONSTRAINT fk_corporate_event_disclosure FOREIGN KEY (disclosure_id) REFERENCES disclosure (id),
    CONSTRAINT chk_corporate_event_type CHECK (event_type IN (
        'STOCK_SPLIT', 'REVERSE_SPLIT', 'BONUS_ISSUE', 'RIGHTS_OFFERING',
        'CAPITAL_REDUCTION', 'MERGER', 'SPIN_OFF', 'STOCK_DIVIDEND'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='가격 연속성을 깨는 기업 이벤트';

CREATE TABLE dividend (
    id                  BIGINT        NOT NULL AUTO_INCREMENT,
    stock_id            INT           NOT NULL,
    fiscal_year         SMALLINT      NOT NULL,
    dividend_kind       VARCHAR(10)   NOT NULL,
    dividend_type       VARCHAR(10)   NOT NULL,
    announced_date      DATE          NULL COMMENT '배당결정 공시일 (PIT 기준)',
    record_date         DATE          NOT NULL COMMENT '배당 기준일',
    ex_dividend_date    DATE          NULL COMMENT '배당락일',
    payment_date        DATE          NULL COMMENT '지급(예정)일',
    dividend_per_share  DECIMAL(15,2) NOT NULL COMMENT '주당 배당금(원) 또는 주식배당 주수',
    dividend_yield      DECIMAL(8,4)  NULL COMMENT '시가배당률(%)',
    disclosure_id       BIGINT        NULL,
    source              VARCHAR(10)   NOT NULL,
    created_at          DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at          DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_dividend (stock_id, record_date, dividend_kind, dividend_type),
    KEY idx_dividend_ex_date (ex_dividend_date),
    CONSTRAINT fk_dividend_stock      FOREIGN KEY (stock_id)      REFERENCES stock (id),
    CONSTRAINT fk_dividend_disclosure FOREIGN KEY (disclosure_id) REFERENCES disclosure (id),
    CONSTRAINT chk_dividend_kind   CHECK (dividend_kind IN ('ANNUAL', 'INTERIM', 'QUARTERLY')),
    CONSTRAINT chk_dividend_type   CHECK (dividend_type IN ('CASH', 'STOCK')),
    CONSTRAINT chk_dividend_source CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='배당 (종목 단위)';

-- ───────────────────────── 재무 (원천) ─────────────────────────

CREATE TABLE financial_report (
    id              BIGINT      NOT NULL AUTO_INCREMENT,
    company_id      INT         NOT NULL,
    fiscal_year     SMALLINT    NOT NULL COMMENT '사업연도',
    report_code     VARCHAR(10) NOT NULL,
    fs_div          VARCHAR(3)  NOT NULL,
    period_end      DATE        NOT NULL COMMENT '보고 기간 종료일',
    disclosure_id   BIGINT      NOT NULL COMMENT '이 버전의 공시 (원본 또는 정정본)',
    available_date  DATE        NOT NULL COMMENT '= disclosure.available_date',
    is_latest       BOOLEAN     NOT NULL COMMENT '같은 보고서 중 최신 정정본 여부',
    currency        CHAR(3)     NOT NULL DEFAULT 'KRW',
    collected_at    DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_financial_report (company_id, fiscal_year, report_code, fs_div, disclosure_id),
    KEY idx_financial_report_latest (company_id, fs_div, is_latest),
    KEY idx_financial_report_available (company_id, fs_div, available_date),
    CONSTRAINT fk_financial_report_company    FOREIGN KEY (company_id)    REFERENCES company (id),
    CONSTRAINT fk_financial_report_disclosure FOREIGN KEY (disclosure_id) REFERENCES disclosure (id),
    CONSTRAINT chk_financial_report_code   CHECK (report_code IN ('Q1', 'H1', 'Q3', 'ANNUAL')),
    CONSTRAINT chk_financial_report_fs_div CHECK (fs_div IN ('CFS', 'OFS'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='재무 보고서 버전 (정정공시는 새 행)';

CREATE TABLE fs_account (
    id              INT          NOT NULL AUTO_INCREMENT,
    statement_type  VARCHAR(3)   NOT NULL,
    account_id      VARCHAR(200) NOT NULL COMMENT 'DART account_id',
    account_name    VARCHAR(200) NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uk_fs_account (statement_type, account_id, account_name),
    CONSTRAINT chk_fs_account_statement_type CHECK (statement_type IN ('BS', 'IS', 'CIS', 'CF', 'SCE'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='DART 계정 사전';

CREATE TABLE financial_item (
    id                   BIGINT        NOT NULL AUTO_INCREMENT,
    financial_report_id  BIGINT        NOT NULL,
    fs_account_id        INT           NOT NULL,
    amount               DECIMAL(24,2) NULL COMMENT '당기 금액 (분기·반기 손익은 3개월 값)',
    cumulative_amount    DECIMAL(24,2) NULL COMMENT '당기 누적 금액',
    ord                  INT           NULL COMMENT 'DART 표시 순서',
    PRIMARY KEY (id),
    UNIQUE KEY uk_financial_item (financial_report_id, fs_account_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='DART 재무제표 원본 항목. 물리 FK 없음';

-- ───────────────────────── 수집 이력 ─────────────────────────

CREATE TABLE collection_run (
    id             BIGINT      NOT NULL AUTO_INCREMENT,
    job_name       VARCHAR(50) NOT NULL,
    target_date    DATE        NULL COMMENT '수집 대상 일자 (백필은 시작일)',
    params         JSON        NULL COMMENT '실행 조건',
    status         VARCHAR(10) NOT NULL,
    total_count    INT         NULL,
    success_count  INT         NULL,
    started_at     DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at    DATETIME    NULL,
    error_message  TEXT        NULL,
    PRIMARY KEY (id),
    KEY idx_collection_run_job_date (job_name, target_date),
    CONSTRAINT chk_collection_run_status CHECK (status IN ('RUNNING', 'SUCCESS', 'FAILED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='수집 실행 이력';

CREATE TABLE collection_failure (
    id             BIGINT       NOT NULL AUTO_INCREMENT,
    run_id         BIGINT       NOT NULL,
    target_key     VARCHAR(100) NOT NULL COMMENT '실패 대상 (종목코드, 접수번호 등)',
    tr_id          VARCHAR(30)  NULL COMMENT '호출한 API·TR 식별자',
    error_code     VARCHAR(50)  NULL,
    error_message  TEXT         NULL,
    retry_count    INT          NOT NULL DEFAULT 0,
    resolved_at    DATETIME     NULL COMMENT 'NULL = 미해결',
    created_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_collection_failure_run (run_id),
    KEY idx_collection_failure_unresolved (resolved_at, created_at),
    CONSTRAINT fk_collection_failure_run FOREIGN KEY (run_id) REFERENCES collection_run (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='종목 단위 수집 실패 (미해결만 재수집)';
