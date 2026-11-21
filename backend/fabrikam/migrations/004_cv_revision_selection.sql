ALTER TABLE cv_revisions
  ADD COLUMN cv_selection jsonb CHECK (jsonb_typeof(cv_selection) = 'object');
