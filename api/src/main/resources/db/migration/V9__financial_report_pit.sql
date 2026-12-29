-- 재무제표 (#17): DART 재무 API는 정정공시의 최종본만 준다. 백필로 받은 정정본은 정정본의 공시일을 available_date로 두고
-- (보수적, 미래참조 방지) 그 보고서 원본의 공시일은 first_available_date에 따로 둔다. 출처도 기록한다.
-- 아직 재무 행이 없어(테이블만 있음) NOT NULL을 바로 건다.
ALTER TABLE financial_report ADD COLUMN first_available_date DATE NOT NULL;
ALTER TABLE financial_report ADD COLUMN source VARCHAR(10) NOT NULL DEFAULT 'DART';
ALTER TABLE financial_report ADD CONSTRAINT chk_financial_report_source
    CHECK (source IN ('DATA_GO_KR', 'LS', 'DART', 'NAVER', 'CALC'));
ALTER TABLE financial_report ADD CONSTRAINT chk_financial_report_first_available
    CHECK (first_available_date <= available_date);
COMMENT ON COLUMN financial_report.first_available_date IS '그 보고서 원본의 공시 다음 거래일 (#17)';
COMMENT ON COLUMN financial_report.available_date IS '이 버전의 공시 다음 거래일. 백필 정정본은 정정일 기준 (#17)';
