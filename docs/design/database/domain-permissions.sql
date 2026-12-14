-- PostgreSQL 16, revisions 0061 and 0062. Run as the migration administrator with
-- psql -X -v runtime_role=... -v designer_role=... -f domain-permissions.sql
-- Supply two dedicated existing logins. No passwords or role creation here.
\set ON_ERROR_STOP on
\if :{?runtime_role}
\else
  \set runtime_role ''
\endif
\if :{?designer_role}
\else
  \set designer_role ''
\endif
\if :{?mf_revert_domain_permissions}
\else
  \set mf_revert_domain_permissions off
\endif

BEGIN;
SET LOCAL search_path = pg_catalog;
SET LOCAL lock_timeout = '5s';
-- Pass psql values as SQL literals, never raw identifiers or PL/pgSQL text.
SELECT set_config('mf.runtime_role', :'runtime_role', true) AS runtime,
       set_config('mf.designer_role', :'designer_role', true) AS designer,
       set_config('mf.revert_domain_permissions', :'mf_revert_domain_permissions', true) AS undo
\gset mf_input_

DO $domains$
DECLARE
    runtime_name text := current_setting('mf.runtime_role');
    designer_name text := current_setting('mf.designer_role');
    undo boolean := current_setting('mf.revert_domain_permissions')::boolean;
    verb text := CASE WHEN undo THEN 'REVOKE' ELSE 'GRANT' END;
    direction text := CASE WHEN undo THEN 'FROM' ELSE 'TO' END;
    who record;
    runtime_id oid;
    designer_id oid;
    area text;
    fixed text;
    ns oid;
    ns_owner oid;
    approved text[];
    physical text[];
    children text[] := '{}';
    child record;
    table_list text;
    sequence_list text;
    obj record;
    wanted boolean;
    privilege text;
BEGIN
    IF (SELECT count(*) FROM public.alembic_version) <> 1 OR NOT EXISTS (
        SELECT FROM public.alembic_version WHERE version_num IN ('0061_domain_schemas', '0062_config_documents')
    ) THEN
        RAISE EXCEPTION 'Expected Alembic revision 0061 or 0062';
    END IF;
    SELECT oid INTO runtime_id FROM pg_roles WHERE rolname::text = runtime_name;
    SELECT oid INTO designer_id FROM pg_roles WHERE rolname::text = designer_name;
    IF runtime_id IS NULL OR designer_id IS NULL OR runtime_id = designer_id THEN
        RAISE EXCEPTION 'Specify distinct existing runtime_role and designer_role logins';
    END IF;
    FOR who IN SELECT * FROM pg_roles WHERE oid IN (runtime_id, designer_id) LOOP
        IF NOT who.rolcanlogin OR who.rolsuper OR who.rolcreaterole OR who.rolcreatedb
           OR who.rolreplication OR who.rolbypassrls OR who.rolconnlimit = 0
           OR who.rolvaliduntil <= now() OR who.rolname IN (current_user, session_user)
           OR lower(who.rolname) IN ('public','current_user','session_user','current_role','none')
           OR EXISTS (SELECT FROM pg_auth_members WHERE member = who.oid)
           OR EXISTS (SELECT FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member
                      WHERE m.roleid=who.oid AND NOT r.rolsuper AND r.rolname NOT IN (current_user, session_user))
           OR NOT has_database_privilege(who.oid, current_database(), 'CONNECT')
           OR has_database_privilege(who.oid, current_database(), 'CREATE')
           OR has_schema_privilege(who.oid, 'public', 'CREATE')
           OR has_table_privilege(who.oid, 'public.alembic_version', 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
        THEN
            RAISE EXCEPTION 'Use a dedicated, unprivileged application login: %', who.rolname;
        END IF;
    END LOOP;

    -- Readiness reports the pinned version without adding public to search_path.
    EXECUTE format('%s USAGE ON SCHEMA public %s %I, %I', verb, direction, runtime_name, designer_name);
    EXECUTE format('%s SELECT ON TABLE public.alembic_version %s %I, %I',
                   verb, direction, runtime_name, designer_name);

    LOCK TABLE studio.forms IN SHARE ROW EXCLUSIVE MODE;
    IF EXISTS (
        SELECT FROM studio.forms f WHERE f.storage_mode IN ('physical_table','business_table')
        AND (f.tenant_id IS NULL OR f.tenant_id < 1 OR f.table_name IS NULL
             OR octet_length(f.table_name) > 63 OR NOT (
                 f.table_name ~ '^(business|analysis)_[a-z][a-z0-9_]*$'
                 OR f.table_name ~ ('^t' || f.tenant_id || '_(business|analysis)_[a-z][a-z0-9_]*$')
             ))
    ) THEN
        RAISE EXCEPTION 'Resolve invalid physical table bindings first';
    END IF;
    SELECT ARRAY(SELECT DISTINCT f.table_name::text FROM studio.forms f
                 WHERE f.storage_mode IN ('physical_table','business_table') ORDER BY 1) INTO physical;

    -- Opt-in detail tables are designer-owned, including paused tables which
    -- retain line identities and deletion history. Derive each allowed name
    -- from the tenant, form and field IDs and verify its actual parent FK.
    LOCK TABLE studio.form_physical_tables IN SHARE MODE;
    FOR child IN
        SELECT r.tenant_id, r.form_id, r.base_table_name, r.part_count,
               f.table_name, v.item ->> 'field_id' AS field_id,
               json_array_length(r.config -> 'fields') AS field_count
        FROM studio.form_physical_tables r
        LEFT JOIN studio.forms f ON f.tenant_id=r.tenant_id AND f.id=r.form_id
        LEFT JOIN LATERAL json_array_elements(r.config -> 'fields') v(item) ON true
        WHERE r.status IN ('detail_v1','detail_paused')
    LOOP
        IF child.table_name IS DISTINCT FROM child.base_table_name
           OR child.table_name <> ALL(physical) OR child.part_count IS DISTINCT FROM child.field_count
           OR child.field_id IS NULL OR child.field_id !~ '^[1-9][0-9]{0,9}$'
           OR NOT EXISTS (
                SELECT FROM pg_constraint fk
                JOIN pg_class parent ON parent.oid=fk.confrelid
                JOIN pg_class d ON d.oid=fk.conrelid
                WHERE fk.contype='f' AND fk.convalidated AND fk.confdeltype='r'
                  AND parent.relnamespace='business'::regnamespace AND parent.relname=child.table_name
                  AND d.relnamespace=parent.relnamespace
                  AND d.relname::text=format('mf_d_%s_%s_%s', child.tenant_id, child.form_id, child.field_id)
                  AND (SELECT array_agg(a.attname::text ORDER BY k.pos)
                       FROM unnest(fk.conkey) WITH ORDINALITY k(num,pos)
                       JOIN pg_attribute a ON a.attrelid=fk.conrelid AND a.attnum=k.num)
                      = ARRAY['tenant_id','parent_id']
                  AND (SELECT array_agg(a.attname::text ORDER BY k.pos)
                       FROM unnest(fk.confkey) WITH ORDINALITY k(num,pos)
                       JOIN pg_attribute a ON a.attrelid=fk.confrelid AND a.attnum=k.num)
                      = ARRAY['tenant_id','id']
           ) THEN
            RAISE EXCEPTION 'Review detail registration of form %', child.form_id;
        END IF;
        children := array_append(children, format('mf_d_%s_%s_%s', child.tenant_id, child.form_id, child.field_id));
    END LOOP;

    -- Frozen DOMAIN_TABLES_V1. A backup or an unrelated object added to a
    -- module must not inherit the application's grants or ownership.
    FOR area, fixed IN SELECT * FROM (VALUES
            ('iam', 'tenants tenant_domains tenant_invites tenant_exports users user_sessions org_units user_org_memberships roles user_roles role_permissions password_history password_reset_tokens oidc_states'),
            ('system', 'system_settings scheduled_jobs rules notifications'),
            ('studio', 'applications application_roles application_menus application_menu_nodes application_forms component_pages component_page_versions forms form_fields form_layouts form_actions form_permissions form_versions meta_models meta_fields meta_relations menu_items model_versions page_configs form_physical_tables form_physical_fields form_physical_migrations'),
            ('business', 'dynamic_records form_code_sequences factories workshops production_lines equipment sensors sensor_readings products materials bom process_routes sales_orders work_orders operations suppliers customers warehouses inventory shipments inspections defects spc_points capa workers'),
            ('workflow', 'workflow_bindings workflow_defs workflow_def_versions workflow_instances workflow_approvals'),
            ('ontology', 'ontology_objects ontology_fields ontology_relations ontology_object_sources ontology_source_properties ontology_record_metadata ontology_relation_rules ontology_links ontology_mappings ontology_mapping_layouts ontology_candidates ontology_versions ontology_publish_logs'),
            ('integration', 'data_sources data_source_metadata data_source_sync_status mapped_form_sync_bindings mapped_form_sync_runs pipelines pipeline_runs data_quality_rules'),
            ('analytics', 'analytics_shared_metrics analytics_shared_metric_versions reports report_snapshots'),
            ('knowledge', 'knowledge_documents knowledge_chunks knowledge_ingestion_jobs knowledge_extraction_results knowledge_object_links'),
            ('ai', 'ai_agent_skill_definitions ai_agent_tool_definitions ai_conversations ai_messages ai_agent_runs ai_drafts ai_tool_calls ai_memory_entries ai_confirmation_tokens'),
            ('audit', 'audit_logs')
        ) AS inventory(module_name, table_names)
    LOOP
        SELECT oid, nspowner INTO ns, ns_owner FROM pg_namespace WHERE nspname = area;
        IF ns IS NULL OR ns_owner IN (runtime_id, designer_id)
           OR EXISTS (SELECT FROM pg_namespace n, LATERAL aclexplode(n.nspacl) a
                      WHERE n.oid=ns AND a.grantee NOT IN (ns_owner, runtime_id, designer_id))
        THEN
            RAISE EXCEPTION 'Missing schema or unexpected owner or grants on %', area;
        END IF;
        approved := string_to_array(fixed, ' ');
        IF area = 'business' THEN
            approved := approved || physical || children;
        END IF;
        SELECT string_agg(format('%I.%I', area, c.relname), ', ' ORDER BY c.relname)
          INTO table_list FROM pg_class c
          WHERE c.relnamespace=ns AND c.relkind='r' AND c.relname::text = ANY(approved);
        IF (SELECT count(*) FROM pg_class c WHERE c.relnamespace=ns
              AND c.relkind='r' AND c.relname::text = ANY(approved)) <> cardinality(approved)
           OR EXISTS (SELECT FROM pg_class c WHERE c.relnamespace=ns AND c.relkind NOT IN ('i','S')
                      AND (c.relkind <> 'r' OR c.relname::text <> ALL(approved)))
        THEN
            RAISE EXCEPTION 'Missing or unregistered tables in schema %', area;
        END IF;

        EXECUTE format('%s USAGE ON SCHEMA %I %s %I, %I', verb, area, direction, runtime_name, designer_name);
        IF area = 'business' THEN
            IF NOT undo THEN
                EXECUTE format('GRANT CREATE ON SCHEMA business TO %I', designer_name);
            END IF;
            FOR obj IN SELECT * FROM pg_class WHERE relnamespace=ns AND relname::text = ANY(physical || children)
            LOOP
                IF obj.relowner NOT IN (ns_owner, designer_id)
                   OR (SELECT count(*) FROM pg_attribute WHERE attrelid=obj.oid AND NOT attisdropped
                       AND (attname IN ('id','tenant_id','deleted_at','created_by','updated_by','created_at','updated_at')
                            OR CASE WHEN obj.relname::text = ANY(children)
                                    THEN attname IN ('parent_id','line_no','payload')
                                    ELSE attname IN ('source_dynamic_record_id','record_status') END))
                       <> (CASE WHEN obj.relname::text = ANY(children) THEN 10 ELSE 9 END) THEN
                    RAISE EXCEPTION 'Review physical table owner and columns: %', obj.relname;
                END IF;
                IF obj.relowner <> (CASE WHEN undo THEN ns_owner ELSE designer_id END) THEN
                    EXECUTE format('ALTER TABLE business.%I OWNER TO %I', obj.relname,
                                   CASE WHEN undo THEN pg_get_userbyid(ns_owner) ELSE designer_name END);
                END IF;
            END LOOP;
            IF undo THEN
                EXECUTE format('REVOKE CREATE ON SCHEMA business FROM %I', designer_name);
            END IF;
        ELSIF area = 'iam' THEN
            EXECUTE format('%s REFERENCES (id) ON TABLE iam.tenants, iam.users %s %I',
                           verb, direction, designer_name);
        END IF;
        EXECUTE format('%s SELECT, INSERT, UPDATE, DELETE ON TABLE %s %s %I, %I',
                       verb, table_list, direction, runtime_name, designer_name);

        SELECT string_agg(format('%I.%I', area, seq.relname), ', ' ORDER BY seq.relname)
          INTO sequence_list FROM pg_class seq JOIN pg_depend dep ON dep.objid=seq.oid
          JOIN pg_class parent ON parent.oid=dep.refobjid
          WHERE seq.relnamespace=ns AND seq.relkind='S' AND parent.relnamespace=ns
            AND parent.relname::text = ANY(approved) AND dep.deptype IN ('a','i')
            AND dep.classid='pg_class'::regclass AND dep.refclassid='pg_class'::regclass
            AND dep.refobjsubid>0;
        IF sequence_list IS NOT NULL THEN
            EXECUTE format('%s USAGE, SELECT ON SEQUENCE %s %s %I, %I',
                           verb, sequence_list, direction, runtime_name, designer_name);
        END IF;

        -- Check effective rights, including PUBLIC and grants present on a
        -- previous installation. Comma-separated privilege lists mean ANY.
        FOR who IN SELECT oid, rolname FROM pg_roles WHERE oid IN (runtime_id, designer_id) LOOP
            wanted := NOT undo AND who.oid=designer_id AND area='business';
            IF has_schema_privilege(who.oid, ns, 'USAGE') = undo
               OR has_schema_privilege(who.oid, ns, 'CREATE') <> wanted
               OR has_schema_privilege(who.oid, ns, 'USAGE WITH GRANT OPTION,CREATE WITH GRANT OPTION') THEN
                RAISE EXCEPTION 'Unexpected schema privileges for % on %', who.rolname, area;
            END IF;
            FOR obj IN SELECT oid,relname,relowner,relkind FROM pg_class
                       WHERE relnamespace=ns AND relkind IN ('r','S')
            LOOP
                IF obj.relkind='S' THEN
                    IF has_sequence_privilege(who.oid, obj.oid, 'USAGE') = undo
                       OR has_sequence_privilege(who.oid, obj.oid, 'SELECT') = undo
                       OR (obj.relowner <> who.oid AND has_sequence_privilege(who.oid, obj.oid,
                           'UPDATE,USAGE WITH GRANT OPTION,SELECT WITH GRANT OPTION')) THEN
                        RAISE EXCEPTION 'Unexpected sequence permissions for % on %', who.rolname, obj.relname;
                    END IF;
                    CONTINUE;
                END IF;
                FOREACH privilege IN ARRAY ARRAY['SELECT','INSERT','UPDATE','DELETE'] LOOP
                    IF has_table_privilege(who.oid, obj.oid, privilege) = undo THEN
                        RAISE EXCEPTION 'Unexpected % privilege for % on %', privilege, who.rolname, obj.relname;
                    END IF;
                END LOOP;
                IF wanted AND obj.relname::text = ANY(physical || children) AND obj.relowner=designer_id THEN
                    CONTINUE;
                END IF;
                IF obj.relowner = who.oid OR has_table_privilege(who.oid, obj.oid,
                    'TRUNCATE,TRIGGER,REFERENCES,SELECT WITH GRANT OPTION,INSERT WITH GRANT OPTION,UPDATE WITH GRANT OPTION,DELETE WITH GRANT OPTION')
                   OR EXISTS (
                       SELECT FROM pg_attribute a WHERE a.attrelid=obj.oid AND a.attnum>0 AND NOT a.attisdropped
                       AND (has_column_privilege(who.oid, obj.oid, a.attnum, 'REFERENCES') <>
                            (NOT undo AND who.oid=designer_id AND area='iam'
                             AND obj.relname IN ('tenants','users') AND a.attname='id')
                            OR has_column_privilege(who.oid, obj.oid, a.attnum, 'REFERENCES WITH GRANT OPTION'))
                   ) THEN
                    RAISE EXCEPTION 'Unexpected table rights for % on %.%', who.rolname, area, obj.relname;
                END IF;
            END LOOP;
        END LOOP;
    END LOOP;

    EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA business %s SELECT, INSERT, UPDATE, DELETE ON TABLES %s %I',
                   designer_name, verb, direction, runtime_name);
    EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA business %s USAGE, SELECT ON SEQUENCES %s %I',
                   designer_name, verb, direction, runtime_name);
    IF (SELECT count(*) FROM pg_default_acl d, LATERAL aclexplode(d.defaclacl) a
        WHERE d.defaclrole=designer_id AND d.defaclnamespace='business'::regnamespace
          AND d.defaclobjtype IN ('r','S') AND a.grantee=runtime_id)
            <> (CASE WHEN undo THEN 0 ELSE 6 END)
       OR EXISTS (
        SELECT FROM pg_default_acl d, LATERAL aclexplode(d.defaclacl) a
        WHERE d.defaclrole=designer_id AND d.defaclnamespace IN (0,'business'::regnamespace)
          AND d.defaclobjtype IN ('r','S') AND a.grantee <> designer_id
          AND (undo OR d.defaclnamespace=0 OR a.grantee<>runtime_id OR a.is_grantable
               OR (d.defaclobjtype='r' AND a.privilege_type NOT IN ('SELECT','INSERT','UPDATE','DELETE'))
               OR (d.defaclobjtype='S' AND a.privilege_type NOT IN ('USAGE','SELECT')))
    ) THEN
        RAISE EXCEPTION 'Review conflicting designer default privileges';
    END IF;
    RAISE NOTICE 'Verified module privileges for runtime % and designer % (revert=%)', runtime_name, designer_name, undo;
END
$domains$;
COMMIT;
\unset mf_revert_domain_permissions
