-- BaySync MySQL Schema (run this in MySQL Workbench)
CREATE DATABASE IF NOT EXISTS baysync
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE baysync;

CREATE TABLE IF NOT EXISTS shop_config (
  id INT PRIMARY KEY,
  shift_start VARCHAR(5) NOT NULL DEFAULT '09:00',
  shift_end VARCHAR(5) NOT NULL DEFAULT '16:00',
  active_plan_id VARCHAR(64) NOT NULL,
  proposed_plan_id VARCHAR(64) NULL
);

CREATE TABLE IF NOT EXISTS bays (
  id VARCHAR(32) PRIMARY KEY,
  name VARCHAR(120) NOT NULL,
  bay_type VARCHAR(16) NOT NULL
);

CREATE TABLE IF NOT EXISTS technicians (
  id VARCHAR(64) PRIMARY KEY,
  name VARCHAR(120) NOT NULL,
  skills_json TEXT NOT NULL,
  available TINYINT(1) NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS parts (
  id VARCHAR(64) PRIMARY KEY,
  name VARCHAR(120) NOT NULL,
  eta VARCHAR(5) NOT NULL DEFAULT '09:00',
  available_today TINYINT(1) NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS jobs (
  id VARCHAR(32) PRIMARY KEY,
  name VARCHAR(160) NOT NULL,
  bay_type VARCHAR(16) NOT NULL,
  required_skill VARCHAR(64) NOT NULL,
  duration_minutes INT NOT NULL,
  priority INT NOT NULL,
  promised_deadline VARCHAR(5) NOT NULL,
  required_part_id VARCHAR(64) NULL,
  customer_name VARCHAR(120) NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS plans (
  plan_id VARCHAR(64) PRIMARY KEY,
  role VARCHAR(24) NOT NULL,
  sort_order INT NOT NULL DEFAULT 0,
  label VARCHAR(120) NULL,
  description TEXT NULL,
  metrics_json TEXT NULL,
  shift_start VARCHAR(5) NOT NULL DEFAULT '09:00',
  shift_end VARCHAR(5) NOT NULL DEFAULT '16:00',
  approved TINYINT(1) NOT NULL DEFAULT 0,
  created_at VARCHAR(40) NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_jobs (
  id INT AUTO_INCREMENT PRIMARY KEY,
  plan_id VARCHAR(64) NOT NULL,
  job_id VARCHAR(32) NOT NULL,
  bay_id VARCHAR(32) NOT NULL,
  technician_id VARCHAR(64) NOT NULL,
  start_time VARCHAR(5) NOT NULL,
  end_time VARCHAR(5) NOT NULL,
  day_offset INT NOT NULL DEFAULT 0,
  status VARCHAR(24) NOT NULL DEFAULT 'scheduled',
  INDEX idx_sched_plan (plan_id)
);

CREATE TABLE IF NOT EXISTS changelog (
  id INT AUTO_INCREMENT PRIMARY KEY,
  timestamp VARCHAR(40) NOT NULL,
  action VARCHAR(24) NOT NULL,
  events_json TEXT NOT NULL,
  summary TEXT NOT NULL,
  approved_by VARCHAR(120) NULL,
  plan_id VARCHAR(64) NOT NULL
);
