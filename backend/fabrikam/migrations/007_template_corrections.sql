ALTER TABLE jobs
  ADD COLUMN correction_proposal_id text REFERENCES template_proposals(id) ON DELETE CASCADE,
  ADD COLUMN correction_revision integer CHECK (correction_revision >= 0),
  ADD COLUMN correction_instruction text CHECK (char_length(correction_instruction) BETWEEN 1 AND 500),
  ADD COLUMN correction_result jsonb,
  DROP CONSTRAINT jobs_inputs_check,
  ADD CONSTRAINT jobs_inputs_check CHECK (
    (num_nonnulls(proposal_id, correction_proposal_id) = 1
      AND num_nonnulls(candidate_id, cv_revision_id, version_id,
        generation_number, job_title, hiring_company, keep_label_field_ids) = 0) OR
    (num_nonnulls(proposal_id, correction_proposal_id) = 0
      AND num_nonnulls(candidate_id, cv_revision_id, version_id,
        generation_number, job_title, hiring_company) = 6)
  ),
  ADD CONSTRAINT jobs_correction_check CHECK (
    (correction_proposal_id IS NOT NULL) = (correction_revision IS NOT NULL)
      AND (correction_instruction IS NOT NULL) =
        (correction_proposal_id IS NOT NULL AND state IN ('queued', 'running', 'retry_wait'))
      AND (correction_result IS NOT NULL) =
        (correction_proposal_id IS NOT NULL AND state = 'succeeded')
  );

CREATE UNIQUE INDEX jobs_active_correction ON jobs (correction_proposal_id)
  WHERE correction_proposal_id IS NOT NULL AND state IN ('queued', 'running', 'retry_wait');
