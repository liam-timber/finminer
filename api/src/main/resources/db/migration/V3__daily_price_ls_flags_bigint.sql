-- finminer V3: daily_price LS 수정 플래그 컬럼 확장 (#14)
-- LS t8410 jongchk(수정구분)는 비트 플래그 값이라 SMALLINT(최대 32,767)를 넘는다.
--   실측: 005930 2018-05-04 (50:1 액면분할) jongchk = 1073745924 (0x40000804), rate = -98.00
-- 부호 있는 32비트를 넘는 플래그(0x80000000)도 담을 수 있게 BIGINT로. daily_price는 아직 비어 있어 변환 비용 없음

ALTER TABLE daily_price
    ALTER COLUMN ls_jongchk  TYPE BIGINT,
    ALTER COLUMN ls_pricechk TYPE BIGINT;

COMMENT ON COLUMN daily_price.ls_jongchk IS 'LS t8410 jongchk(수정구분) 원본. 비트 플래그 (예: 0x40000804 = 액면분할 등). 0 = 이벤트 없음 → #20 수정주가';
COMMENT ON COLUMN daily_price.ls_pricechk IS 'LS t8410 pricechk(수정주가반영항목) 원본';
COMMENT ON COLUMN daily_price.ls_rate IS 'LS t8410 rate(수정비율, %) 원본. 예: 50:1 분할 = -98.00';
