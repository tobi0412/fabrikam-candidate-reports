-- Retain retired checklist values and job warnings from the prototype.
ALTER TABLE template_versions ALTER COLUMN checklist DROP NOT NULL;
ALTER TABLE jobs
  DROP CONSTRAINT jobs_check,
  DROP CONSTRAINT jobs_check4,
  ADD CONSTRAINT jobs_inputs_check CHECK (
    (proposal_id IS NOT NULL AND num_nonnulls(candidate_id, cv_revision_id, version_id,
      generation_number, job_title, hiring_company, keep_label_field_ids) = 0) OR
    (proposal_id IS NULL AND num_nonnulls(candidate_id, cv_revision_id, version_id,
      generation_number, job_title, hiring_company) = 6)
  ),
  ADD CONSTRAINT jobs_legacy_warning_check CHECK (
    warning_code IS NULL OR (candidate_id IS NOT NULL AND
      (state = 'succeeded' OR (state = 'failed' AND error_code = 'not_a_cv')))
  );

UPDATE jobs j SET state = 'failed', error_code = 'not_a_cv'
FROM report_artifacts a
WHERE j.id = a.job_id AND j.state = 'succeeded'
  AND (a.extraction ->> 'document_kind') IS DISTINCT FROM 'cv';

WITH downloads AS (
  SELECT c.id AS candidate_id, eligible.id AS artifact_id
  FROM candidates c
  LEFT JOIN LATERAL (
    SELECT a.id
    FROM jobs j JOIN report_artifacts a ON a.job_id = j.id
    WHERE j.candidate_id = c.id AND j.state = 'succeeded'
      AND a.extraction ->> 'document_kind' = 'cv'
    ORDER BY j.generation_number DESC LIMIT 1
  ) eligible ON TRUE
)
UPDATE candidates c SET available_artifact_id = d.artifact_id
FROM downloads d
WHERE c.id = d.candidate_id
  AND c.available_artifact_id IS DISTINCT FROM d.artifact_id;
