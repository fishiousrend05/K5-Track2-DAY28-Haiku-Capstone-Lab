#!/bin/bash
# Chạy MỘT lần khi volume pg-data rỗng (docker-entrypoint-initdb.d).
# Đổi schema sau này = migration hoặc `make clean && make up`.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v cdc_pw="$CDC_PASSWORD" \
  -v ingest_pw="$INGEST_DB_PASSWORD" \
  -v app_pw="$APP_DB_PASSWORD" \
  -v airflow_pw="$AIRFLOW_DB_PASSWORD" \
  -v litellm_pw="$LITELLM_DB_PASSWORD" \
  -v langfuse_pw="$LANGFUSE_DB_PASSWORD" \
  -v agent_pw="$AGENT_DB_PASSWORD" <<'SQL'
-- ---------- vai trò (tối thiểu quyền)
CREATE ROLE cdc         LOGIN REPLICATION PASSWORD :'cdc_pw';
CREATE ROLE ingest      LOGIN PASSWORD :'ingest_pw';
CREATE ROLE agent_app   LOGIN PASSWORD :'app_pw';
CREATE ROLE airflow     LOGIN PASSWORD :'airflow_pw';
CREATE ROLE litellm     LOGIN PASSWORD :'litellm_pw';
CREATE ROLE langfuse    LOGIN PASSWORD :'langfuse_pw';
CREATE ROLE agent_state LOGIN PASSWORD :'agent_pw';

-- ---------- database (mỗi service một DB riêng, là chủ DB của mình)
CREATE DATABASE airflow  OWNER airflow;
CREATE DATABASE litellm  OWNER litellm;
CREATE DATABASE langfuse OWNER langfuse;
CREATE DATABASE agent    OWNER agent_state;

REVOKE CONNECT ON DATABASE capstone, airflow, litellm, langfuse, agent FROM PUBLIC;
GRANT  CONNECT ON DATABASE airflow  TO airflow;
GRANT  CONNECT ON DATABASE litellm  TO litellm;
GRANT  CONNECT ON DATABASE langfuse TO langfuse;
GRANT  CONNECT ON DATABASE agent    TO agent_state;
GRANT  CONNECT ON DATABASE capstone TO cdc, ingest, agent_app;

-- ---------- capstone: nguồn CRM/ERP + serving
\connect capstone
CREATE EXTENSION IF NOT EXISTS vector;
REVOKE ALL ON SCHEMA public FROM PUBLIC;

CREATE SCHEMA crm;
CREATE SCHEMA erp;
CREATE SCHEMA serving;

CREATE OR REPLACE FUNCTION public.set_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END $$;

-- Lưu ý: KHÔNG có CHECK trần hạn mức theo phân khúc ở nguồn: contract (Silver) phải bắt được dòng vượt trần.
CREATE TABLE crm.accounts (
  id            text PRIMARY KEY CHECK (id ~ '^C-[0-9]+$'),
  display_name  text NOT NULL,
  region        text NOT NULL,
  segment       text NOT NULL CHECK (segment IN ('sme','mid','enterprise')),
  status        text NOT NULL CHECK (status IN ('active','paused','pending')),
  credit_vnd    bigint NOT NULL CHECK (credit_vnd >= 0),
  updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE erp.orders (
  id          text PRIMARY KEY CHECK (id ~ '^O-[0-9]+$'),
  account_id  text NOT NULL REFERENCES crm.accounts(id) ON DELETE CASCADE,
  amount_vnd  bigint NOT NULL CHECK (amount_vnd >= 0),
  status      text NOT NULL CHECK (status IN ('draft','confirmed','paid')),
  updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON erp.orders (account_id);

CREATE TABLE erp.credit_requests (
  id               text PRIMARY KEY CHECK (id ~ '^R-[0-9]+$'),
  account_id       text NOT NULL REFERENCES crm.accounts(id) ON DELETE CASCADE,
  requested_vnd    bigint NOT NULL CHECK (requested_vnd > 0),
  reason           text NOT NULL,
  status           text NOT NULL CHECK (status IN ('submitted','approved','rejected')),
  idempotency_key  text NOT NULL UNIQUE CHECK (length(idempotency_key) BETWEEN 8 AND 80),
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON erp.credit_requests (account_id);

CREATE TRIGGER trg_accounts_updated        BEFORE UPDATE ON crm.accounts        FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();
CREATE TRIGGER trg_orders_updated          BEFORE UPDATE ON erp.orders          FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();
CREATE TRIGGER trg_credit_requests_updated BEFORE UPDATE ON erp.credit_requests FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

-- Bảng phục vụ do bước publish ghi (kèm gold_version)
CREATE TABLE serving.account_features (
  account_id           text PRIMARY KEY,
  display_name         text,
  region               text,
  segment              text,
  status               text,
  credit_vnd           bigint,
  confirmed_orders     integer NOT NULL DEFAULT 0,
  confirmed_total_vnd  bigint  NOT NULL DEFAULT 0,
  open_requests        integer NOT NULL DEFAULT 0,
  gold_version         bigint  NOT NULL,
  published_at         timestamptz NOT NULL DEFAULT now()
);

-- ---------- quyền
-- cdc: đọc 3 bảng nguồn (Debezium snapshot + replication slot)
GRANT USAGE  ON SCHEMA crm, erp TO cdc;
GRANT SELECT ON crm.accounts, erp.orders, erp.credit_requests TO cdc;

-- ingest: chỉ serving
GRANT USAGE ON SCHEMA serving TO ingest;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA serving TO ingest;
ALTER DEFAULT PRIVILEGES IN SCHEMA serving GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO ingest;

-- agent_app: đọc CRM/ERP/serving, CHỈ INSERT credit_requests (đủ cho INSERT ... ON CONFLICT DO NOTHING)
GRANT USAGE  ON SCHEMA crm, erp, serving TO agent_app;
GRANT SELECT ON ALL TABLES IN SCHEMA crm, erp, serving TO agent_app;
GRANT INSERT ON erp.credit_requests TO agent_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA serving GRANT SELECT ON TABLES TO agent_app;

-- ---------- CDC publication (Debezium dùng publication.autocreate.mode=disabled)
CREATE PUBLICATION day28_publication FOR TABLE crm.accounts, erp.orders, erp.credit_requests;
SQL

echo "init: roles, databases, schemas, publication created"
