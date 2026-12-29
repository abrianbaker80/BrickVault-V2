-- A confirmed tare may support successive, individually recorded scale samples.
ALTER TABLE brickvault.intake_receipt_evidence
    DROP CONSTRAINT intake_receipt_evidence_tare_job_id_key;
