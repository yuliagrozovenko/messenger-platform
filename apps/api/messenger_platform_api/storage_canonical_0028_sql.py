"""Immutable codec snapshot installed by migration0028. Do not edit in place.

Copied from qualified storage_canonical_sql.py (b85d78a6280aa707579852e4790b1b222
058d55b60f4e7d96d8f3958d5374d18). Future changes require a new version/revision.

Importing this module executes no DDL and changes no runtime writer/grant.
JSONB has already discarded some original numeric spellings (e.g. 1e0 -> 1).
This codec accepts only visible canonical signed64 integer scalar text; it cannot
attest pre-JSONB spelling. Historical Python bytes/length parity is a cutover gate.
The builder reconstructs an envelope, not proof of persistence or authorization.
Bounds include object keys as nodes. Root depth is0; UTF8 output is bounded32KiB.
UTF8 PostgreSQL text/JSONB cannot represent NUL or lone surrogate code points;
the codec does not claim the larger domain of arbitrary Python strings.
Database parameter/de-TOAST allocation is outside this codec's resource boundary.
"""

CANONICAL_MAX_DEPTH = 64
CANONICAL_MAX_NODES = 4096
CANONICAL_MAX_OBJECT_KEYS = 256
CANONICAL_MAX_ARRAY_ITEMS = 1024
CANONICAL_MAX_BYTES = 32768
CANONICAL_MAX_FLAT_INPUT_BYTES = 262144

JSON_QUOTE_V1_SQL = r"""CREATE FUNCTION public.storage_json_quote_v1(
    source_text text, remaining_bytes integer) RETURNS text
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE SECURITY INVOKER
SET search_path = pg_catalog AS $$
DECLARE
    encoded text; required_bytes integer; occurrences integer; point integer; piece text;
BEGIN
    IF getdatabaseencoding()<>'UTF8' THEN
        RAISE EXCEPTION 'storage_canonical_utf8_required' USING ERRCODE='23514';
    END IF;
    IF source_text IS NULL OR remaining_bytes IS NULL OR remaining_bytes<2 OR remaining_bytes>32768 THEN
        RAISE EXCEPTION 'storage_canonical_byte_bound' USING ERRCODE='23514';
    END IF;
    IF octet_length(source_text)>remaining_bytes-2 THEN
        RAISE EXCEPTION 'storage_canonical_byte_bound' USING ERRCODE='23514';
    END IF;
    required_bytes := octet_length(source_text)+2;
    FOREACH point IN ARRAY ARRAY[34,92,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,
                                17,18,19,20,21,22,23,24,25,26,27,28,29,30,31] LOOP
        occurrences := char_length(source_text)-char_length(replace(source_text,chr(point),''));
        required_bytes := required_bytes+occurrences*CASE WHEN point IN (34,92,8,9,10,12,13) THEN 1 ELSE 5 END;
        IF required_bytes>remaining_bytes THEN
            RAISE EXCEPTION 'storage_canonical_byte_bound' USING ERRCODE='23514';
        END IF;
    END LOOP;
    -- Bounded replacement passes avoid repeated UTF8 prefix scans and quadratic
    -- per-character concatenation. Inserted escapes contain no control bytes.
    encoded := replace(replace(source_text,chr(92),chr(92)||chr(92)),'"',chr(92)||'"');
    FOR point IN 1..31 LOOP
        piece := chr(92)||CASE point WHEN 8 THEN 'b' WHEN 9 THEN 't' WHEN 10 THEN 'n'
            WHEN 12 THEN 'f' WHEN 13 THEN 'r' ELSE 'u'||lpad(to_hex(point),4,'0') END;
        encoded := replace(encoded,chr(point),piece);
    END LOOP;
    RETURN '"'||encoded||'"';
END $$"""

JSON_WALK_V1_SQL = r"""CREATE FUNCTION public.storage_json_walk_v1(
    payload jsonb, depth integer, remaining_nodes integer, remaining_bytes integer)
RETURNS TABLE(encoded text,node_count integer,encoded_bytes integer)
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE SECURITY INVOKER
SET search_path = pg_catalog AS $$
DECLARE
    kind text; result_text text; used_nodes integer := 1; used_bytes integer;
    token text; integer_value bigint; numeric_value numeric; keys text[]; key_name text; count_items integer;
    item_index integer; first_item boolean := true; child_text text; child_nodes integer;
    child_bytes integer; delimiter text; minimum_key_bytes integer; flat_input_bytes integer;
BEGIN
    IF getdatabaseencoding()<>'UTF8' THEN
        RAISE EXCEPTION 'storage_canonical_utf8_required' USING ERRCODE='23514';
    END IF;
    IF payload IS NULL THEN
        RAISE EXCEPTION 'storage_canonical_sql_null' USING ERRCODE='23514';
    END IF;
    kind := jsonb_typeof(payload);
    -- Container empty-path and scalar strip-nulls return the flat input datum.
    -- Empty-path on a scalar would reconstruct/copy it before this bound; avoid
    -- that seam. Parameter/deTOAST allocation remains outside the codec boundary.
    IF kind IN ('object','array') THEN
        flat_input_bytes := pg_column_size(payload#>ARRAY[]::text[]);
    ELSE
        flat_input_bytes := pg_column_size(jsonb_strip_nulls(payload));
    END IF;
    IF flat_input_bytes>262144 THEN
        RAISE EXCEPTION 'storage_canonical_input_bound' USING ERRCODE='23514';
    END IF;
    IF depth IS NULL OR depth<0 OR depth>64 THEN
        RAISE EXCEPTION 'storage_canonical_depth_bound' USING ERRCODE='23514';
    END IF;
    IF remaining_nodes IS NULL OR remaining_nodes<1 OR remaining_nodes>4096 THEN
        RAISE EXCEPTION 'storage_canonical_node_bound' USING ERRCODE='23514';
    END IF;
    IF remaining_bytes IS NULL OR remaining_bytes<0 OR remaining_bytes>32768 THEN
        RAISE EXCEPTION 'storage_canonical_byte_bound' USING ERRCODE='23514';
    END IF;
    IF kind='string' THEN
        result_text := public.storage_json_quote_v1(payload#>>'{}',remaining_bytes);
    ELSIF kind='null' THEN
        result_text := 'null';
    ELSIF kind='boolean' THEN
        result_text := payload::text;
    ELSIF kind='number' THEN
        numeric_value := payload::numeric;
        IF numeric_value < -9223372036854775808::numeric OR numeric_value > 9223372036854775807::numeric THEN
            RAISE EXCEPTION 'storage_canonical_integer_bound' USING ERRCODE='23514';
        END IF;
        token := payload::text;
        -- Never cast/round a fractional value into an accepted integer. JSONB
        -- may already have normalized an exponent before this function is called.
        IF char_length(token)>20 THEN
            RAISE EXCEPTION 'storage_canonical_integer_required' USING ERRCODE='23514';
        END IF;
        IF token !~ '^(0|-?[1-9][0-9]*)$' THEN
            RAISE EXCEPTION 'storage_canonical_integer_required' USING ERRCODE='23514';
        END IF;
        BEGIN
            integer_value := token::bigint;
        EXCEPTION WHEN numeric_value_out_of_range OR invalid_text_representation THEN
            RAISE EXCEPTION 'storage_canonical_integer_bound' USING ERRCODE='23514';
        END;
        IF integer_value::text<>token THEN
            RAISE EXCEPTION 'storage_canonical_integer_required' USING ERRCODE='23514';
        END IF;
        result_text := token;
    ELSIF kind IN ('object','array') THEN
        IF kind='object' THEN
            -- Bound the retained key list before ordering; never sort an
            -- unlimited JSONB object as the first operation of this codec.
            keys := ARRAY(SELECT jsonb_object_keys(payload) LIMIT 257);
            IF cardinality(keys)>256 THEN
                RAISE EXCEPTION 'storage_canonical_object_bound' USING ERRCODE='23514';
            END IF;
            minimum_key_bytes := 2+greatest(cardinality(keys)-1,0);
            FOREACH key_name IN ARRAY keys LOOP
                IF octet_length(key_name)>remaining_bytes-2 THEN
                    RAISE EXCEPTION 'storage_canonical_byte_bound' USING ERRCODE='23514';
                END IF;
                -- Quotes+colon+at least one value byte, plus braces/commas.
                minimum_key_bytes := minimum_key_bytes+octet_length(key_name)+4;
                IF minimum_key_bytes>remaining_bytes THEN
                    RAISE EXCEPTION 'storage_canonical_byte_bound' USING ERRCODE='23514';
                END IF;
            END LOOP;
            result_text := '{'; delimiter := '}';
        ELSE
            count_items := jsonb_array_length(payload);
            IF count_items>1024 THEN
                RAISE EXCEPTION 'storage_canonical_array_bound' USING ERRCODE='23514';
            END IF;
            result_text := '['; delimiter := ']';
        END IF;
        used_bytes := 1;
        IF remaining_bytes<2 THEN
            RAISE EXCEPTION 'storage_canonical_byte_bound' USING ERRCODE='23514';
        END IF;
        IF kind='object' THEN
            FOR key_name IN SELECT entries.key_name FROM unnest(keys) AS entries(key_name)
                ORDER BY convert_to(entries.key_name,'UTF8') LOOP
                IF NOT first_item THEN
                    IF used_bytes+2>remaining_bytes THEN
                        RAISE EXCEPTION 'storage_canonical_byte_bound' USING ERRCODE='23514';
                    END IF;
                    result_text := result_text||','; used_bytes := used_bytes+1;
                END IF;
                used_nodes := used_nodes+1; -- An object key is one string node.
                IF used_nodes>=remaining_nodes THEN
                    RAISE EXCEPTION 'storage_canonical_node_bound' USING ERRCODE='23514';
                END IF;
                token := public.storage_json_quote_v1(key_name,remaining_bytes-used_bytes-1);
                child_bytes := octet_length(token)+1;
                IF used_bytes+child_bytes+1>remaining_bytes THEN
                    RAISE EXCEPTION 'storage_canonical_byte_bound' USING ERRCODE='23514';
                END IF;
                result_text := result_text||token||':'; used_bytes := used_bytes+child_bytes;
                SELECT child.encoded,child.node_count,child.encoded_bytes INTO child_text,child_nodes,child_bytes
                    FROM public.storage_json_walk_v1(payload->key_name,depth+1,
                        remaining_nodes-used_nodes,remaining_bytes-used_bytes-1) AS child;
                result_text := result_text||child_text; used_nodes := used_nodes+child_nodes;
                used_bytes := used_bytes+child_bytes; first_item := false;
            END LOOP;
        ELSE
            FOR item_index IN 0..count_items-1 LOOP
                IF NOT first_item THEN
                    IF used_bytes+2>remaining_bytes THEN
                        RAISE EXCEPTION 'storage_canonical_byte_bound' USING ERRCODE='23514';
                    END IF;
                    result_text := result_text||','; used_bytes := used_bytes+1;
                END IF;
                SELECT child.encoded,child.node_count,child.encoded_bytes INTO child_text,child_nodes,child_bytes
                    FROM public.storage_json_walk_v1(payload->item_index,depth+1,
                        remaining_nodes-used_nodes,remaining_bytes-used_bytes-1) AS child;
                result_text := result_text||child_text; used_nodes := used_nodes+child_nodes;
                used_bytes := used_bytes+child_bytes; first_item := false;
            END LOOP;
        END IF;
        result_text := result_text||delimiter;
    ELSE
        RAISE EXCEPTION 'storage_canonical_type' USING ERRCODE='23514';
    END IF;
    used_bytes := octet_length(result_text);
    IF used_bytes>remaining_bytes THEN
        RAISE EXCEPTION 'storage_canonical_byte_bound' USING ERRCODE='23514';
    END IF;
    RETURN QUERY SELECT result_text,used_nodes,used_bytes;
END $$"""

CANONICAL_JSON_V1_SQL = r"""CREATE FUNCTION public.storage_canonical_json_v1(payload jsonb) RETURNS text
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE SECURITY INVOKER
SET search_path = pg_catalog AS $$
DECLARE result_text text;
BEGIN
    SELECT result.encoded INTO result_text FROM public.storage_json_walk_v1(payload,0,4096,32768) AS result;
    RETURN result_text;
END $$"""

INBOX_CHANGE_METADATA_V1_SQL = r"""CREATE FUNCTION public.inbox_change_metadata_v1(
    receipt public.inbox_changes) RETURNS bytea
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE SECURITY INVOKER
SET search_path = pg_catalog AS $$
DECLARE snapshot_bytes integer; resource_bytes integer;
BEGIN
    IF getdatabaseencoding()<>'UTF8' THEN
        RAISE EXCEPTION 'storage_canonical_utf8_required' USING ERRCODE='23514';
    END IF;
    IF receipt.id IS NULL OR receipt.tenant_id IS NULL OR receipt.account_id IS NULL
        OR receipt.sequence IS NULL OR receipt.command_scope IS NULL OR receipt.idempotency_key IS NULL
        OR receipt.request_hash IS NULL OR receipt.action IS NULL OR receipt.object_version IS NULL
        OR receipt.actor_user_id IS NULL OR receipt.actor_membership_id IS NULL OR receipt.actor_session_id IS NULL
        OR receipt.response_snapshot IS NULL OR receipt.resource_metadata IS NULL THEN
        RAISE EXCEPTION 'storage_canonical_receipt_required' USING ERRCODE='23514';
    END IF;
    IF receipt.sequence<=0 OR receipt.object_version<=0
        OR octet_length(receipt.command_scope) NOT BETWEEN 1 AND 256
        OR octet_length(receipt.idempotency_key) NOT BETWEEN 1 AND 128
        OR octet_length(receipt.action) NOT BETWEEN 1 AND 64 OR octet_length(receipt.request_hash)<>64 THEN
        RAISE EXCEPTION 'storage_canonical_receipt_shape' USING ERRCODE='23514';
    END IF;
    IF receipt.command_scope !~ '^[!-~]+$' OR receipt.idempotency_key !~ '^[!-~]+$'
        OR receipt.action !~ '^[a-z_]+$' OR receipt.request_hash !~ '^[0-9a-f]{64}$'
        OR jsonb_typeof(receipt.response_snapshot)<>'object' OR jsonb_typeof(receipt.resource_metadata)<>'object' THEN
        RAISE EXCEPTION 'storage_canonical_receipt_shape' USING ERRCODE='23514';
    END IF;
    snapshot_bytes := pg_column_size(receipt.response_snapshot#>ARRAY[]::text[]);
    resource_bytes := pg_column_size(receipt.resource_metadata#>ARRAY[]::text[]);
    -- Fixed scalar limits above leave <=8KiB for envelope framing. Bound both
    -- source JSONB datums BEFORE jsonb_build_object copies them into a new value.
    IF snapshot_bytes>253952 OR resource_bytes>253952 OR snapshot_bytes+resource_bytes>253952 THEN
        RAISE EXCEPTION 'storage_canonical_input_bound' USING ERRCODE='23514';
    END IF;
    RETURN convert_to(public.storage_canonical_json_v1(jsonb_build_object(
        'change_id',receipt.id::text,'tenant_id',receipt.tenant_id::text,'account_id',receipt.account_id::text,
        'sequence',receipt.sequence,'command_scope',receipt.command_scope,'idempotency_key',receipt.idempotency_key,
        'request_hash',receipt.request_hash,'action',receipt.action,'object_version',receipt.object_version,
        'actor_user_id',receipt.actor_user_id::text,'actor_membership_id',receipt.actor_membership_id::text,
        'actor_session_id',receipt.actor_session_id::text,'conversation_id',receipt.conversation_id::text,
        'note_id',receipt.note_id::text,'label_id',receipt.label_id::text,'saved_reply_id',receipt.saved_reply_id::text,
        'response_snapshot',receipt.response_snapshot,'resource_metadata',receipt.resource_metadata)),'UTF8');
END $$"""

STORAGE_CANONICAL_SIGNATURES = (
    "public.storage_json_quote_v1(text,integer)",
    "public.storage_json_walk_v1(jsonb,integer,integer,integer)",
    "public.storage_canonical_json_v1(jsonb)",
    "public.inbox_change_metadata_v1(public.inbox_changes)",
)
STORAGE_CANONICAL_REVOKES = tuple(
    "REVOKE ALL ON FUNCTION " + signature + " FROM PUBLIC" for signature in STORAGE_CANONICAL_SIGNATURES
)
STORAGE_CANONICAL_DDL = (
    JSON_QUOTE_V1_SQL, JSON_WALK_V1_SQL, CANONICAL_JSON_V1_SQL, INBOX_CHANGE_METADATA_V1_SQL,
    *STORAGE_CANONICAL_REVOKES,
)
