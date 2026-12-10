-- Neon PostgreSQL schema. Safe to run more than once.
CREATE TABLE IF NOT EXISTS jobs (
    id               SERIAL PRIMARY KEY,
    title            VARCHAR(150) NOT NULL,
    slug             VARCHAR(180) UNIQUE NOT NULL,
    description      TEXT,
    responsibilities TEXT,
    requirements     TEXT,
    location         VARCHAR(100),
    employment_type  VARCHAR(50)  NOT NULL DEFAULT 'Full Time',
    posted_on        DATE NOT NULL DEFAULT CURRENT_DATE,
    deadline         DATE,
    status           VARCHAR(20)  NOT NULL DEFAULT 'draft'
                     CHECK (status IN ('draft', 'published', 'archived')),
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS applications (
    id         SERIAL PRIMARY KEY,
    job_id     INT          NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    full_name  VARCHAR(100) NOT NULL,
    phone      VARCHAR(20)  NOT NULL,
    consent    BOOLEAN      NOT NULL,
    status     VARCHAR(20)  NOT NULL DEFAULT 'New'
               CHECK (status IN ('New', 'Contacted', 'Interview', 'Hired', 'Rejected')),
    created_at TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS admins (
    id            SERIAL PRIMARY KEY,
    username      VARCHAR(50) UNIQUE NOT NULL,
    password_hash TEXT        NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_applications_job ON applications(job_id);
CREATE INDEX IF NOT EXISTS idx_applications_status ON applications(status);

-- Homepage video (managed in Admin > Videos). Only one video can be featured at a time.
CREATE TABLE IF NOT EXISTS videos (
    id          SERIAL PRIMARY KEY,
    title       VARCHAR(150) NOT NULL,
    youtube_id  VARCHAR(11)  NOT NULL,
    description VARCHAR(300),
    thumb_data  BYTEA,                 -- optional custom thumbnail; NULL = use YouTube's own
    thumb_type  VARCHAR(20),
    is_featured BOOLEAN      NOT NULL DEFAULT false,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_featured_video ON videos ((is_featured)) WHERE is_featured;

-- Add columns to databases created before job dates were introduced.
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS posted_on DATE NOT NULL DEFAULT CURRENT_DATE;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS deadline DATE;

-- Public website content editable from Admin > Website Content.
CREATE TABLE IF NOT EXISTS site_content (
    id SMALLINT PRIMARY KEY CHECK (id = 1),
    content JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Device-bound offline license request workflow.
CREATE TABLE IF NOT EXISTS license_requests (
 id BIGSERIAL PRIMARY KEY,
 customer_name VARCHAR(120) NOT NULL,
 customer_email VARCHAR(254) NOT NULL,
 product_code VARCHAR(60) NOT NULL,
 hardware_id VARCHAR(180) NOT NULL,
 payment_note VARCHAR(150),
 proof_data BYTEA NOT NULL,
 proof_mime VARCHAR(30) NOT NULL,
 access_hash CHAR(64) NOT NULL UNIQUE,
 status VARCHAR(16) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
 license_key TEXT,
 admin_note VARCHAR(500),
 approved_by INTEGER REFERENCES admins(id) ON DELETE SET NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 reviewed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_license_requests_status ON license_requests(status, created_at DESC);

-- ---------------------------------------------------------------------------
-- Licensing phase 2 (W-03, W-27): activation key format v1, desktop app requests.
-- Only adds and relaxes, so the old web form and admin page keep working.
-- ---------------------------------------------------------------------------
ALTER TABLE license_requests
  -- id given to the app and the customer; never expose the sequential row id
  ADD COLUMN IF NOT EXISTS public_id VARCHAR(64) NOT NULL UNIQUE
      DEFAULT replace(gen_random_uuid()::text, '-', ''),
  ADD COLUMN IF NOT EXISTS source VARCHAR(3) NOT NULL DEFAULT 'web' CHECK (source IN ('web', 'app')),
  ADD COLUMN IF NOT EXISTS restaurant VARCHAR(100),
  ADD COLUMN IF NOT EXISTS contact VARCHAR(200),
  ADD COLUMN IF NOT EXISTS paid BOOLEAN NOT NULL DEFAULT false,
  -- computed, so keys issued by the old signer after this migration are flagged too
  ADD COLUMN IF NOT EXISTS legacy BOOLEAN NOT NULL
      GENERATED ALWAYS AS (COALESCE(left(license_key, 7) = 'NATRA1.', false)) STORED;

-- The app sends no name, email or screenshot.
ALTER TABLE license_requests
  ALTER COLUMN customer_name DROP NOT NULL,
  ALTER COLUMN customer_email DROP NOT NULL,
  ALTER COLUMN proof_data DROP NOT NULL,
  ALTER COLUMN proof_mime DROP NOT NULL;

ALTER TABLE license_requests
  DROP CONSTRAINT IF EXISTS license_requests_status_check,
  ADD CONSTRAINT license_requests_status_check
      CHECK (status IN ('awaiting_proof', 'pending', 'approved', 'rejected')),
  DROP CONSTRAINT IF EXISTS license_requests_identity_check,
  ADD CONSTRAINT license_requests_identity_check CHECK (
      (source = 'web' AND customer_name IS NOT NULL AND customer_email IS NOT NULL)
      OR (source = 'app' AND restaurant IS NOT NULL AND contact IS NOT NULL)),
  -- web requests always carry a proof; app requests need one before they become 'pending'.
  -- 'approved' without proof stays possible for the admin override (W-13).
  DROP CONSTRAINT IF EXISTS license_requests_proof_check,
  ADD CONSTRAINT license_requests_proof_check CHECK (
      (proof_data IS NULL) = (proof_mime IS NULL)
      AND (proof_data IS NOT NULL OR (source = 'app' AND status <> 'pending')));

CREATE INDEX IF NOT EXISTS idx_license_requests_machine ON license_requests(hardware_id, status);

-- One row per issued key. A renewal is a new row. Revoke, never delete.
-- Column names follow the app's cloud table (postgres/024) to keep the later mirror simple.
CREATE TABLE IF NOT EXISTS licenses (
  license_id    UUID PRIMARY KEY,           -- same id as inside the signed key
  request_id    BIGINT NOT NULL REFERENCES license_requests(id) ON DELETE RESTRICT,
  machine_code  VARCHAR(19) NOT NULL
                CHECK (machine_code ~ '^[2-9A-HJ-NP-Z]{4}(-[2-9A-HJ-NP-Z]{4}){3}$'),
  customer      VARCHAR(200) NOT NULL CHECK (length(btrim(customer)) > 0),
  kid           VARCHAR(32) NOT NULL CHECK (kid ~ '^[a-z0-9_-]{1,32}$'),
  license_key   TEXT NOT NULL CHECK (length(license_key) <= 4096
                AND license_key ~ '^[A-Za-z0-9_-]+[.][A-Za-z0-9_-]+$'),
  issued_at     TIMESTAMPTZ NOT NULL,
  expires_at    TIMESTAMPTZ,                -- NULL = perpetual
  revoked       BOOLEAN NOT NULL DEFAULT false,
  revoked_at    TIMESTAMPTZ,
  revoke_reason VARCHAR(500),
  issued_by     INTEGER REFERENCES admins(id) ON DELETE SET NULL,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (expires_at IS NULL OR expires_at > issued_at),
  CHECK (revoked = (revoked_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_licenses_request ON licenses(request_id);
CREATE INDEX IF NOT EXISTS idx_licenses_machine ON licenses(machine_code);
CREATE INDEX IF NOT EXISTS idx_licenses_issued ON licenses(issued_at);   -- daily issue cap (W-17)

-- Who did what. No foreign keys: entries must outlive what they describe.
CREATE TABLE IF NOT EXISTS license_audit (
  id         BIGSERIAL PRIMARY KEY,
  actor      VARCHAR(50) NOT NULL,          -- admin username, kept as text
  action     VARCHAR(16) NOT NULL CHECK (action IN
             ('approve', 'reject', 'revoke', 'renew', 'mark_paid', 'unmark_paid')),
  request_id BIGINT,
  license_id UUID,
  note       VARCHAR(500),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_license_audit_request ON license_audit(request_id, created_at);

-- Counters that survive restarts and are shared by all gunicorn workers.
CREATE TABLE IF NOT EXISTS rate_limits (
  bucket       VARCHAR(100) NOT NULL,       -- e.g. 'req-ip:<hash>'
  window_start TIMESTAMPTZ  NOT NULL,
  hits         INTEGER      NOT NULL DEFAULT 1 CHECK (hits > 0),
  PRIMARY KEY (bucket, window_start)
);
CREATE INDEX IF NOT EXISTS idx_rate_limits_window ON rate_limits(window_start);
