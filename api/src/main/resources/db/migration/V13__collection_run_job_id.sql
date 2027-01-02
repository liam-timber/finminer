-- finminer V13: 실행 기록에 큐 작업 ID와 진행 중 상태 (#203, Airflow 도입 1단계)
-- Airflow DAG가 큐에 넣은 작업의 결과를 job_id로 찾는다. 재시도·미룸은 같은 작업 ID로 행이 여러 개 생기므로
-- 중간 상태를 FAILED와 나눈다: RETRYING(다시 시도 예정), DEFERRED(예산 초과 등으로 미룸). FAILED는 최종 실패만.
-- (그 전에는 미룸도 FAILED로 남아 하루 수천 줄이 진짜 실패를 가렸다)

ALTER TABLE collection_run ADD COLUMN job_id VARCHAR(64) NULL;
CREATE INDEX idx_collection_run_job_id ON collection_run (job_id);

ALTER TABLE collection_run DROP CONSTRAINT chk_collection_run_status;
ALTER TABLE collection_run ADD CONSTRAINT chk_collection_run_status
    CHECK (status IN ('RUNNING', 'SUCCESS', 'FAILED', 'RETRYING', 'DEFERRED'));

-- 이미 있는 미룸 기록(FAILED + '미룸: ...')을 DEFERRED로
UPDATE collection_run SET status = 'DEFERRED' WHERE status = 'FAILED' AND error_message LIKE '미룸:%';

COMMENT ON COLUMN collection_run.job_id IS '큐 작업 ID (Job.id). 재시도·미룸은 같은 ID로 행이 여러 개, 마지막 행이 현재 상태 (#203)';
COMMENT ON COLUMN collection_run.status IS 'RUNNING, SUCCESS, FAILED(최종 실패), RETRYING(다시 시도 예정), DEFERRED(미룸)';
