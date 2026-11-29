-- Additive File Version History schema. Safe to apply once; no existing rows
-- or encrypted objects are changed. Do not execute automatically against live DBs.
ALTER TABLE stored_files ADD COLUMN version_number INTEGER NOT NULL DEFAULT 1;
ALTER TABLE stored_files ADD COLUMN current_version_at DATETIME NULL;
ALTER TABLE stored_files ADD COLUMN current_version_uploader_id INTEGER NULL;

CREATE TABLE file_versions (
    id INTEGER NOT NULL AUTO_INCREMENT PRIMARY KEY,
    file_id INTEGER NOT NULL,
    owner_id INTEGER NOT NULL,
    version_number INTEGER NOT NULL,
    original_name VARCHAR(255) NOT NULL,
    content_type VARCHAR(255) NOT NULL,
    size_bytes BIGINT NOT NULL DEFAULT 0,
    stored_name VARCHAR(100) NOT NULL UNIQUE,
    encryption_version INTEGER NOT NULL DEFAULT 0,
    wrapped_data_key VARCHAR(512) NULL,
    encryption_key_id VARCHAR(100) NULL,
    storage_backend VARCHAR(20) NOT NULL DEFAULT 'local',
    uploader_id INTEGER NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_file_version_number UNIQUE (file_id, version_number),
    CONSTRAINT fk_file_versions_file FOREIGN KEY (file_id) REFERENCES stored_files(id) ON DELETE CASCADE,
    CONSTRAINT fk_file_versions_owner FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE,
    CONSTRAINT fk_file_versions_uploader FOREIGN KEY (uploader_id) REFERENCES users(id) ON DELETE SET NULL,
    INDEX ix_file_versions_file_id (file_id),
    INDEX ix_file_versions_owner_id (owner_id)
);
