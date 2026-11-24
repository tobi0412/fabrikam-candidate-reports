ALTER TABLE jobs ADD COLUMN template_analysis_progress jsonb
  CHECK (template_analysis_progress IS NULL OR proposal_id IS NOT NULL);

ALTER TABLE template_proposals ADD COLUMN editable_targets jsonb;
