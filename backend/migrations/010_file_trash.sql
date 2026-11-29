-- Additive Trash metadata. Apply manually after reviewing the target database.
-- Existing rows remain active because both columns are nullable.
SET @trash_deleted_at_exists = (
    SELECT COUNT(*) FROM information_schema.columns
    WHERE table_schema = DATABASE() AND table_name = 'stored_files' AND column_name = 'deleted_at'
);
SET @sql = IF(@trash_deleted_at_exists = 0,
    'ALTER TABLE stored_files ADD COLUMN deleted_at DATETIME NULL', 'SELECT 1');
PREPARE add_trash_deleted_at FROM @sql;
EXECUTE add_trash_deleted_at;
DEALLOCATE PREPARE add_trash_deleted_at;

SET @trash_folder_name_exists = (
    SELECT COUNT(*) FROM information_schema.columns
    WHERE table_schema = DATABASE() AND table_name = 'stored_files' AND column_name = 'deleted_folder_name'
);
SET @sql = IF(@trash_folder_name_exists = 0,
    'ALTER TABLE stored_files ADD COLUMN deleted_folder_name VARCHAR(255) NULL', 'SELECT 1');
PREPARE add_trash_folder_name FROM @sql;
EXECUTE add_trash_folder_name;
DEALLOCATE PREPARE add_trash_folder_name;
