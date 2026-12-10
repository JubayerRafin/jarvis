-- Phase 4: application documents are drafts linked to a tracked job.
ALTER TABLE drafts ADD COLUMN job_id INTEGER REFERENCES job_applications(id) ON DELETE SET NULL;
