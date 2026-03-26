-- Create users table in winaudit schema
CREATE SCHEMA IF NOT EXISTS winaudit;

CREATE TABLE IF NOT EXISTS winaudit.users (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    email VARCHAR(100) UNIQUE NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role VARCHAR(50) DEFAULT 'user',
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Create index on email for faster lookups
CREATE INDEX IF NOT EXISTS idx_users_email ON winaudit.users(email);

-- Create a default admin user (password: admin123)
-- Password hash is generated using werkzeug's generate_password_hash
-- You should change this password after first login
INSERT INTO winaudit.users (name, email, password_hash, role) 
VALUES ('Admin', 'admin@wewin.com', 'pbkdf2:sha256:600000$example$hash', 'admin')
ON CONFLICT (email) DO NOTHING;

