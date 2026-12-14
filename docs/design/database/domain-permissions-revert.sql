-- Run before downgrading 0061 with the same two -v role arguments.
-- Restore registered table ownership to the business schema owner and
-- remove the scoped default ACLs before DROP SCHEMA ... RESTRICT.
\set ON_ERROR_STOP on
\set mf_revert_domain_permissions on
\ir domain-permissions.sql
