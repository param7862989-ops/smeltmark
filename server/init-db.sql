-- Runs once, when the database is first made. The app's role must not be a superuser or have
-- BYPASSRLS, or row-level security is skipped.
\set ON_ERROR_STOP on
\getenv password APP_PASSWORD
CREATE ROLE smeltmark LOGIN PASSWORD :'password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
CREATE DATABASE smeltmark OWNER smeltmark;
