-- Additive, non-destructive user security/session and preference tables.
-- This migration is documented for manual review and is not run by this file.
SET @user_session_version_exists = (
    SELECT COUNT(*) FROM information_schema.columns
    WHERE table_schema = DATABASE() AND table_name = 'users' AND column_name = 'session_version'
);
SET @sql = IF(@user_session_version_exists = 0,
    'ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0', 'SELECT 1');
PREPARE add_user_session_version FROM @sql;
EXECUTE add_user_session_version;
DEALLOCATE PREPARE add_user_session_version;

CREATE TABLE IF NOT EXISTS auth_sessions (
    session_id VARCHAR(36) NOT NULL,
    user_id INT NOT NULL,
    user_agent VARCHAR(512) NULL,
    ip_address VARCHAR(64) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_active_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at DATETIME NOT NULL,
    revoked_at DATETIME NULL,
    PRIMARY KEY (session_id),
    INDEX ix_auth_sessions_user_id (user_id),
    INDEX ix_auth_sessions_expires_at (expires_at),
    CONSTRAINT fk_auth_session_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_preferences (
    user_id INT NOT NULL,
    preferences_json TEXT NOT NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id),
    CONSTRAINT fk_user_preferences_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
