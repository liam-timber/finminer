-- 배당 (#18): 공공데이터포털 금융위원회_주식배당정보를 넣기 위한 변경
-- 1) 주당 배당: 주식배당은 주당 0.005주처럼 소수 3자리 이상, 외국 기업·일부 우선주 현금배당도 소수 3자리 이상 (예: 3778.553원)
ALTER TABLE dividend ALTER COLUMN dividend_per_share TYPE NUMERIC(18,6);
ALTER TABLE dividend ADD CONSTRAINT chk_dividend_per_share CHECK (dividend_per_share > 0);

-- 2) 출처의 배당률 원본. 현금배당은 그 당시 액면 대비 %(출처의 액면가 칸은 지금 액면이라 함께 쓰면 안 됨),
--    주식배당은 주당 교부 주식 수 x 100. 금액이 없는 옛 행을 나중에 그 당시 액면으로 다시 계산할 때 쓴다
ALTER TABLE dividend ADD COLUMN dividend_rate NUMERIC(14,6) NULL;
COMMENT ON COLUMN dividend.dividend_rate IS '출처 배당률(%) 원본: 현금은 그 당시 액면 대비, 주식은 주당 교부 주식 수 x 100';
COMMENT ON COLUMN dividend.dividend_per_share IS '주당 배당금(원) 또는 주식배당 주수 (주당 교부 주식 수)';
