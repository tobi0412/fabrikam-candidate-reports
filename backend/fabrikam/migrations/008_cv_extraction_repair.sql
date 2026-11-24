ALTER TABLE jobs ADD COLUMN cv_extraction_repair jsonb
  CHECK (cv_extraction_repair IS NULL OR candidate_id IS NOT NULL);
