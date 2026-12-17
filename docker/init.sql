-- The app role must not be a superuser or have BYPASSRLS, or row-level security is skipped.
CREATE ROLE smeltmark LOGIN PASSWORD 'smeltmark' CREATEDB NOSUPERUSER NOBYPASSRLS;
CREATE DATABASE smeltmark OWNER smeltmark;
