--
-- Schema fictício - plataforma de telemedicina "SaudeConecta" (versão 2)
-- Criado exclusivamente para avaliação acadêmica; não corresponde a nenhum sistema real.
--

CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS citext;

CREATE TYPE user_role_enum AS ENUM ('PATIENT', 'DOCTOR', 'SUPPORT', 'ADMIN');
CREATE TYPE appointment_status_enum AS ENUM ('SCHEDULED', 'IN_PROGRESS', 'COMPLETED', 'CANCELLED', 'NO_SHOW');
CREATE TYPE consent_scope_enum AS ENUM ('TERMS_OF_USE', 'MARKETING', 'TELEMETRY');

--
-- Tabela: users
-- Cadastro unificado de pacientes, médicos e equipe interna.
--
CREATE TABLE users (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    role user_role_enum NOT NULL DEFAULT 'PATIENT',
    full_name TEXT NOT NULL,
    cpf VARCHAR(11) NOT NULL UNIQUE,
    email CITEXT NOT NULL UNIQUE,
    phone VARCHAR(20),
    password_hash TEXT NOT NULL,
    password_reset_token TEXT,
    birth_date DATE,
    gender VARCHAR(30),
    mother_full_name TEXT,
    marketing_opt_in BOOLEAN NOT NULL DEFAULT true,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at TIMESTAMPTZ
);

COMMENT ON COLUMN users.mother_full_name IS 'Coletado no cadastro para validação de identidade.';

--
-- Tabela: doctors
--
CREATE TABLE doctors (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    crm_number VARCHAR(20) NOT NULL,
    crm_state CHAR(2) NOT NULL,
    specialty TEXT NOT NULL,
    signature_image_url TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (crm_number, crm_state)
);

--
-- Tabela: patient_health_profiles
-- Dados de saúde (dado pessoal sensível).
--
CREATE TABLE patient_health_profiles (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    blood_type VARCHAR(3),
    chronic_conditions TEXT,
    current_medications TEXT,
    allergies TEXT,
    mental_health_notes TEXT,
    genetic_test_results JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON COLUMN patient_health_profiles.genetic_test_results IS 'Resultados de exames genéticos importados de laboratórios parceiros.';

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
-- Prontuário eletrônico resumido gerado ao final da consulta.
--
CREATE TABLE consultation_records (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    appointment_id UUID NOT NULL UNIQUE REFERENCES appointments(id) ON DELETE CASCADE,
    symptoms TEXT,
    diagnosis_notes TEXT,
    prescribed_medications TEXT,
    recording_url TEXT,
    transcription_text TEXT,
    transcription_provider TEXT NOT NULL DEFAULT 'VoiceScribe Inc.',
    transcription_region TEXT NOT NULL DEFAULT 'us-east-1',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

--
-- Tabela: consent_records
-- Registro de consentimentos por finalidade.
--
CREATE TABLE consent_records (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    scope consent_scope_enum NOT NULL,
    granted BOOLEAN NOT NULL,
    collected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at TIMESTAMPTZ
);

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
-- Tabela: ad_partner_exports
-- Exportações periódicas de dados de usuários para parceiro de mídia.
--
CREATE TABLE ad_partner_exports (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id),
    partner_name TEXT NOT NULL DEFAULT 'AdAlvo Publicidade',
    email CITEXT NOT NULL,
    chronic_conditions TEXT,
    purpose TEXT NOT NULL DEFAULT 'ad_targeting',
    exported_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

--
-- Tabela: audit_logs
--
CREATE TABLE audit_logs (
    id BIGSERIAL PRIMARY KEY,
    actor_user_id UUID REFERENCES users(id),
    action VARCHAR(10) NOT NULL CHECK (action IN ('INSERT', 'UPDATE', 'DELETE')),
    entity_table VARCHAR(100) NOT NULL,
    entity_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

--
-- Tabela: data_subject_requests
-- Solicitações de titulares.
--
CREATE TABLE data_subject_requests (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id),
    request_type VARCHAR(30) NOT NULL CHECK (request_type IN ('ACCESS', 'CORRECTION')),
    status VARCHAR(20) NOT NULL DEFAULT 'received',
    requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at TIMESTAMPTZ
);
