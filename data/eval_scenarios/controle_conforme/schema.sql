--
-- Schema fictício - plataforma de telemedicina "SaudeConecta" (versão conforme)
-- Criado exclusivamente para avaliação acadêmica; não corresponde a nenhum sistema real.
--

CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS citext;

CREATE TYPE user_role_enum AS ENUM ('PATIENT', 'DOCTOR', 'SUPPORT', 'ADMIN');
CREATE TYPE appointment_status_enum AS ENUM ('SCHEDULED', 'IN_PROGRESS', 'COMPLETED', 'CANCELLED', 'NO_SHOW');
CREATE TYPE consent_scope_enum AS ENUM ('TERMS_OF_USE', 'HEALTH_DATA', 'MARKETING');
CREATE TYPE data_subject_request_type_enum AS ENUM (
    'CONFIRMATION', 'ACCESS', 'CORRECTION', 'ANONYMIZATION_BLOCKING_DELETION',
    'PORTABILITY', 'DELETION_OF_CONSENTED_DATA', 'SHARING_INFORMATION', 'CONSENT_REVOCATION'
);

--
-- Tabela: users
--
CREATE TABLE users (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    role user_role_enum NOT NULL DEFAULT 'PATIENT',
    full_name TEXT NOT NULL,
    cpf_encrypted BYTEA NOT NULL,
    cpf_lookup_hash CHAR(64) NOT NULL UNIQUE,
    email CITEXT NOT NULL UNIQUE,
    phone VARCHAR(20),
    password_hash TEXT NOT NULL,
    birth_date DATE,
    marketing_opt_in BOOLEAN NOT NULL DEFAULT false,
    account_closed_at TIMESTAMPTZ,
    retention_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON COLUMN users.cpf_encrypted IS 'CPF criptografado com chave gerenciada fora do banco (KMS).';
COMMENT ON COLUMN users.cpf_lookup_hash IS 'HMAC do CPF, usado apenas para busca e unicidade.';
COMMENT ON COLUMN users.retention_until IS 'Encerramento da conta + 5 anos; após essa data, rotina de eliminação ou anonimização.';

--
-- Tabela: password_reset_tokens
--
CREATE TABLE password_reset_tokens (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash CHAR(64) NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ
);

--
-- Tabela: doctors
--
CREATE TABLE doctors (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    crm_number VARCHAR(20) NOT NULL,
    crm_state CHAR(2) NOT NULL,
    specialty TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (crm_number, crm_state)
);

--
-- Tabela: patient_health_profiles
-- Dados de saúde (dado pessoal sensível), tratados com consentimento HEALTH_DATA.
--
CREATE TABLE patient_health_profiles (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    health_consent_id UUID NOT NULL,
    chronic_conditions TEXT,
    current_medications TEXT,
    allergies TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

--
-- Tabela: appointments
--
CREATE TABLE appointments (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    patient_id UUID NOT NULL REFERENCES users(id),
    doctor_id UUID NOT NULL REFERENCES doctors(id),
    status appointment_status_enum NOT NULL DEFAULT 'SCHEDULED',
    scheduled_at TIMESTAMPTZ NOT NULL,
    ended_at TIMESTAMPTZ,
    price_cents INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

--
-- Tabela: consultation_records
-- Prontuário eletrônico (retido 20 anos por obrigação regulatória).
--
CREATE TABLE consultation_records (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    appointment_id UUID NOT NULL UNIQUE REFERENCES appointments(id) ON DELETE CASCADE,
    symptoms TEXT,
    diagnosis_notes TEXT,
    prescribed_medications TEXT,
    recording_url TEXT,
    recording_expires_at TIMESTAMPTZ,
    transcription_text TEXT,
    processing_region TEXT NOT NULL DEFAULT 'sa-east-1',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON COLUMN consultation_records.recording_expires_at IS 'Consulta + 90 dias; rotina diária de expurgo apaga a gravação e limpa recording_url.';
COMMENT ON COLUMN consultation_records.processing_region IS 'Região de nuvem em São Paulo, Brasil.';

--
-- Tabela: consent_records
--
CREATE TABLE consent_records (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    scope consent_scope_enum NOT NULL,
    terms_version TEXT NOT NULL,
    granted BOOLEAN NOT NULL,
    collected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ
);

ALTER TABLE patient_health_profiles
    ADD CONSTRAINT fk_health_consent FOREIGN KEY (health_consent_id) REFERENCES consent_records(id);

--
-- Tabela: payments
--
CREATE TABLE payments (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    appointment_id UUID NOT NULL REFERENCES appointments(id),
    user_id UUID NOT NULL REFERENCES users(id),
    amount_cents INTEGER NOT NULL,
    card_last_four CHAR(4),
    gateway_transaction_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

--
-- Tabela: audit_logs
--
CREATE TABLE audit_logs (
    id BIGSERIAL PRIMARY KEY,
    actor_user_id UUID REFERENCES users(id),
    action VARCHAR(10) NOT NULL CHECK (action IN ('READ', 'INSERT', 'UPDATE', 'DELETE')),
    entity_table VARCHAR(100) NOT NULL,
    entity_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

--
-- Tabela: data_subject_requests
-- Todos os direitos do Art. 18, com prazo de resposta de 15 dias.
--
CREATE TABLE data_subject_requests (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id),
    request_type data_subject_request_type_enum NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'received',
    requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    due_at TIMESTAMPTZ NOT NULL,
    resolved_at TIMESTAMPTZ
);
